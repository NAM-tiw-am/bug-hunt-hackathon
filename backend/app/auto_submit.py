"""Server-side auto-submit at level deadline (baseline 7.5).

A level stage whose effective execution close has passed (ends_at + time
adjustments + grace) must not depend on the participant's browser. This
module submits the latest server-saved draft for every participant still
inside that level, marks the per-level status `auto_submitted`, and advances
the pointer - using the SAME transactional submission path and validation as
a manual submit, one `clock_timestamp()` read per transaction, idempotent
under retries, duplicate scheduler runs, worker crashes and a manual submit
racing the deadline (the pointer row lock picks exactly one winner).

Publication is the only close: stages in any pre-close state up to and
including a released-but-unpublished stage are still served, so an end,
evaluate, or release transition racing the scan can never drop the remaining
participants. Once the publication marker commits, the scan is a no-op.
"""

from __future__ import annotations

import json as jsonlib
import logging
from datetime import timedelta

from sqlalchemy import text

from . import flow, security
from .audit import audit_write
from .db import app_session, uuid7
from .errors import ApiError
from .jobs import handler

# PR #67 (AUD-017/REM-050) owns the shared contract under the historical
# underscore names in app.level_submission (upstream renamed the module from
# level_submissions.py); REM-002 Wave 1's extraction intent (worker must not
# import a router module) is preserved — both importers draw from this
# non-router domain module.
from .level_submission import MAX_LOCATIONS, FlagIn, _compute_diff_from_draft, _stage_computed_diff, _validate_flag

log = logging.getLogger("bughunt")

# REM-021: fixed key for the singleton-scheduler pg advisory lock. Every
# worker uses the same constant so exactly one of them holds the scheduler
# lock at any moment; the API health probe also reads it (via pg_locks) to
# report whether a leader is elected.
AUTO_SUBMIT_LEADER_LOCK_KEY = 425542913


def _expired_levels(session) -> list[dict]:
    rows = (
        session.execute(
            text(
                "SELECT st.id, st.event_id, st.ordinal, st.ends_at, st.ended_at, st.grace_seconds, st.config, st.status "
                "FROM app.stages st JOIN app.events e ON e.id = st.event_id "
                "WHERE st.kind = 'level' AND st.status IN ('active', 'ended', 'evaluating', 'released', 'final') "
                "AND st.results_published_at IS NULL "
                "AND st.ends_at IS NOT NULL AND e.status IN ('ready', 'live', 'closed')"
            )
        )
        .mappings()
        .all()
    )
    now = session.execute(text("SELECT clock_timestamp()")).scalar_one()
    out = []
    for r in rows:
        adj = session.execute(
            text("SELECT COALESCE(SUM(delta_seconds), 0) FROM app.time_adjustments WHERE stage_id = CAST(:s AS uuid)"),
            {"s": str(r["id"])},
        ).scalar_one()
        # The effective close is the scheduled deadline, or the actual end
        # time when an organizer closed the stage early. A stage that was
        # ended before the scanner ever saw it must not strand in-flight
        # participants: the deadline promise still applies to it.
        eff_close = r["ends_at"]
        if r["ended_at"] is not None and r["ended_at"] < eff_close:
            eff_close = r["ended_at"]
        eff_end = eff_close + timedelta(seconds=int(adj or 0) + int(r["grace_seconds"] or 0))
        if now > eff_end:
            out.append(dict(r))
    return out


def _pending_participants(session, stage_id: str, level_no: int) -> list[str]:
    rows = session.execute(
        text(
            "SELECT pp.user_id FROM app.participant_progress pp "
            "JOIN app.participant_pointers ptr ON ptr.user_id = pp.user_id "
            "WHERE pp.level_no = :l AND pp.status IN ('locked', 'available', 'in_progress') "
            "AND ptr.level_no = :l AND ptr.node IN ('explain', 'exec') "
            "AND EXISTS (SELECT 1 FROM app.team_members tm JOIN app.teams t ON t.id = tm.team_id "
            "            WHERE tm.user_id = pp.user_id AND t.event_id = pp.event_id) "
            "AND EXISTS (SELECT 1 FROM app.stages st2 WHERE st2.id = CAST(:s AS uuid)) "
            "AND pp.event_id = (SELECT event_id FROM app.stages WHERE id = CAST(:s AS uuid)) "
            "ORDER BY pp.user_id"
        ),
        {"l": int(level_no), "s": stage_id},
    ).all()
    return [str(r[0]) for r in rows]


def _auto_payload_for(
    session, member: dict, user_id: str, level_no: int, challenge_version_id: str, cfg: dict
) -> tuple[dict, dict | None, str]:
    """Build the auto-submit submission payload from the server-saved draft.

    Returns (payload, artifact_meta, note). Invalid draft flags are dropped
    and recorded; empty work yields an explicit empty submission.
    """
    draft_row = (
        session.execute(
            text(
                "SELECT payload FROM app.level_drafts "
                "WHERE author_id = CAST(:u AS uuid) AND event_id = CAST(:e AS uuid) AND level_no = :l"
            ),
            {"u": user_id, "e": str(member["event_id"]), "l": level_no},
        )
        .mappings()
        .first()
    )
    draft = (draft_row["payload"] or {}) if draft_row else {}
    note = "auto-submitted at deadline from the server-saved draft"
    if level_no <= 2:
        flags_out = []
        dropped = 0
        raw_flags = draft.get("flags") or []
        max_flags = int(cfg.get("max_flags_per_level", 12))
        # F-B-09: an over-cap draft is truncated explicitly (recorded in the
        # note), never silently.
        over_cap = max(0, len(raw_flags) - max_flags)
        if over_cap:
            note += f"; {over_cap} draft flag(s) over the {max_flags}-flag cap were dropped"
        for raw in raw_flags[:max_flags]:
            try:
                flag = FlagIn(
                    title=str(raw.get("title") or ""),
                    category=str(raw.get("category") or ""),
                    description=str(raw.get("description") or ""),
                    evidence=raw.get("evidence"),
                    claimed_severity=raw.get("claimed_severity"),
                    locations=[
                        {
                            "file_path": str(loc.get("file_path") or ""),
                            "line_start": int(loc.get("line_start") or 0),
                            "line_end": int(loc.get("line_end") or 0),
                        }
                        for loc in (raw.get("locations") or [])[:MAX_LOCATIONS]
                    ],
                )
                flags_out.append(_validate_flag(session, flag, level_no, challenge_version_id, cfg))
            except (ApiError, ValueError, TypeError, KeyError, IndexError):
                dropped += 1
        if dropped:
            note += f"; {dropped} draft flag(s) failed validation and were dropped"
        return (
            {
                "level_no": level_no,
                "kind": "level_report",
                "flags": flags_out,
                "confirm_empty": True,
                "empty": not flags_out,
                "auto": True,
                "auto_note": note,
            },
            None,
            note,
        )
    # Levels 3-4: compute the diff of the saved workspace against the frozen base.
    # AUD-017 fix: _compute_diff_from_draft takes (session, user_id, event_id,
    # level_no, challenge_version_id); the call below previously dropped the
    # event_id argument, so every L3/4 deadline auto-submit raised TypeError
    # (user_id landed in event_id, level_no in level_no, challenge_version_id
    # shifted into the wrong slot). Event-scoped like the router path: the
    # draft lookup keys on (author, event, level).
    diff = _compute_diff_from_draft(session, user_id, str(member["event_id"]), level_no, challenge_version_id)
    if diff.strip():
        meta = _stage_computed_diff(session, member, user_id, level_no, diff)
        payload = {
            "level_no": level_no,
            "kind": "level_artifact",
            "flags": [],
            "empty": False,
            "auto": True,
            "auto_note": note,
            "artifact": {
                "id": meta["id"],
                "kind": meta["kind"],
                "filename": meta["filename"],
                "sha256": meta["sha256"],
                "size_bytes": int(meta["size_bytes"]),
                "storage_key": meta["storage_key"],
            },
        }
        return payload, meta, note
    empty_note = note + "; no saved changes existed, recorded as an explicit empty submission"
    return (
        {
            "level_no": level_no,
            "kind": "level_artifact",
            "flags": [],
            "empty": True,
            "auto": True,
            "auto_note": empty_note,
        },
        None,
        empty_note,
    )


def _auto_submit_one(member: dict, user_id: str, level_no: int, stage: dict) -> str | None:
    """Transactional auto-submit for one participant. Returns the submission id
    or None when a concurrent writer (manual submit) won the race.

    REM-053: idempotent under retries and duplicate scheduler runs - the
    pointer row is taken FOR UPDATE (flow.get_pointer_for_update), so a
    retried or duplicate scan sees the already-advanced pointer and no-ops
    before inserting anything; the idempotency_key "auto-{submission_id}"
    merely stays unique per attempt, and the award path in evaluator_level.py
    claims with ON CONFLICT so a retry after a crash converges to one
    receipt/one award, never a 500.
    """
    event_id = str(member["event_id"])
    cfg = stage["config"] or {}
    # F-D-02: do the slow work (repo choice read, draft validation, diff and
    # artifact staging) BEFORE taking the stage row lock, so the lock is held
    # only for the fast insert/commit. A phase-1 artifact that ends up unused
    # (a concurrent manual submit won the race) stays 'staged' and is reaped
    # by the artifact cleanup job.
    with app_session() as s:
        choice = s.execute(
            text("SELECT challenge_version_id FROM app.team_repo_choices WHERE team_id = CAST(:t AS uuid)"),
            {"t": str(member["team_id"])},
        ).first()
    payload = artifact_meta = note = None
    challenge_version_id = None
    if choice is not None:
        challenge_version_id = str(choice[0])
        with app_session() as s:
            payload, artifact_meta, note = _auto_payload_for(s, member, user_id, level_no, challenge_version_id, cfg)
    with app_session() as s:
        # REM-002 review M-7 (reviewer follow-up): the STAGE row is locked
        # BEFORE the participant pointer — the same stage -> pointer order as
        # the manual submit path (routers/levels.py) and the workspace fence.
        # The old pointer-first order here inverted against both and re-created
        # the exact deadline-rush AB-BA M-7 was filed against: a participant's
        # manual submit (stage -> pointer) racing this scan for the SAME
        # participant deadlocked, PostgreSQL aborted the manual submit, and
        # the participant got a 500.
        stage_state = (
            s.execute(
                text("SELECT status, results_published_at FROM app.stages WHERE id = CAST(:s AS uuid) FOR UPDATE"),
                {"s": str(stage["id"])},
            )
            .mappings()
            .first()
        )
        ptr = flow.get_pointer_for_update(s, user_id)
        if ptr is None or int(ptr["level_no"]) != level_no or str(ptr["node"]) not in ("explain", "exec"):
            return None  # already advanced elsewhere; idempotent no-op
        st = flow.get_level_status(s, user_id, level_no)
        if st in flow.DONE_STATUSES:
            return None
        if stage_state is None or stage_state["results_published_at"] is not None:
            # The publication marker, not the bare stage status, closes the
            # auto-submit window: a released-but-unpublished stage still owes
            # its in-flight participants the deadline promise. Any job this
            # creates is serialized against publication by the worker-side
            # barrier re-check (jobs.stage_release_blockers).
            return None
        # F-B-03: a paused stage's clock is stopped, so the deadline has not
        # passed; never auto-submit its participants.
        if stage_state["status"] == "paused":
            return None
        now = s.execute(text("SELECT clock_timestamp()")).scalar_one()
        if choice is None:
            # repo never locked and the window closed: record the miss, do not fabricate a submission
            flow.set_level_status(s, user_id, level_no, "missed")
            audit_write(
                s,
                actor_id=None,
                actor_role="system",
                action="level.missed_no_lock",
                entity_type="participant_progress",
                entity_id=user_id,
                request_id="auto-submit",
                details={"level": level_no},
                event_scope=f"event:{event_id}",
            )
            nxt = flow.next_position(level_no, "exec")
            assert nxt is not None
            flow.advance_pointer(s, user_id, nxt[0], nxt[1])
            return "missed"
        submission_id = str(uuid7())
        receipt = security.receipt_code(submission_id, now)
        primary = (payload.get("flags") or [None])[0] if payload.get("flags") else None
        s.execute(
            text(
                "INSERT INTO app.submissions (id, tenant_id, event_id, stage_id, challenge_version_id, team_id, "
                "author_id, kind, idempotency_key, payload, payload_hash, status, receipt_code, title, file_path, "
                "line_start, line_end, received_at) "
                "VALUES (CAST(:id AS uuid), CAST(:t AS uuid), CAST(:ev AS uuid), CAST(:st AS uuid), CAST(:cv AS uuid), "
                "CAST(:team AS uuid), CAST(:au AS uuid), :kind, :idem, CAST(:payload AS jsonb), :ph, 'received', "
                ":receipt, :title, :fp, :ls, :le, :received_at)"
            ),
            {
                "id": submission_id,
                "t": str(member["tenant_id"]),
                "ev": event_id,
                "st": str(stage["id"]),
                "cv": challenge_version_id,
                "team": str(member["team_id"]),
                "au": user_id,
                "kind": payload["kind"],
                "idem": f"auto-{submission_id}",
                "payload": jsonlib.dumps(payload, default=str),
                "ph": security.canonical_payload_hash(payload),
                "receipt": receipt,
                "title": f"Level {level_no} auto-submission",
                "fp": primary.get("file_path") if primary else None,
                "ls": primary.get("line_start") if primary else None,
                "le": primary.get("line_end") if primary else None,
                "received_at": now,
            },
        )
        if artifact_meta is not None:
            s.execute(
                text(
                    "UPDATE app.submission_artifacts SET status = 'submitted', submission_id = CAST(:sid AS uuid) "
                    "WHERE id = CAST(:a AS uuid)"
                ),
                {"sid": submission_id, "a": str(artifact_meta["id"])},
            )
        from .jobs import enqueue

        enqueue(s, "evaluate_level_submission", {"submission_id": submission_id, "level_no": level_no})
        enqueue(s, "refresh_leaderboard", {"stage_id": str(stage["id"])})
        audit_write(
            s,
            actor_id=None,
            actor_role="system",
            action="level.auto_submitted",
            entity_type="submission",
            entity_id=submission_id,
            request_id="auto-submit",
            details={"level": level_no, "receipt": receipt, "note": note[:200]},
            event_scope=f"event:{event_id}",
        )
        nxt = flow.next_position(level_no, "exec")
        assert nxt is not None
        flow.set_level_status(s, user_id, level_no, "auto_submitted", submission_id=submission_id, submitted_at=now)
        flow.advance_pointer(s, user_id, nxt[0], nxt[1])
        if nxt[1] == "explain" and nxt[0] <= flow.LEVEL_COUNT:
            flow.set_level_status(s, user_id, nxt[0], "locked")
        return submission_id


def scan_and_submit() -> int:
    """Scan every expired level and auto-submit its pending participants.

    REM-021: MUST run under the worker leader's pg advisory lock (acquired in
    worker.py); non-leader workers skip it.
    """
    # REM-036: operator kill switch, read once per scan cycle so a flip
    # reaches the worker on its next cycle without a restart (fail closed).
    from .feature_flags import is_enabled as flag_enabled

    if not flag_enabled("flag_auto_submit_enabled"):
        return 0
    count = 0
    with app_session() as session:
        expired = _expired_levels(session)
        pending: list[tuple[dict, str, int, dict]] = []
        for stage in expired:
            stage_info = dict(stage)
            for user_id in _pending_participants(session, str(stage["id"]), int(stage["ordinal"])):
                member = (
                    session.execute(
                        text(
                            "SELECT tm.team_id, t.event_id, e.tenant_id "
                            "FROM app.team_members tm JOIN app.teams t ON t.id = tm.team_id "
                            "JOIN app.events e ON e.id = t.event_id WHERE tm.user_id = CAST(:u AS uuid) LIMIT 1"
                        ),
                        {"u": user_id},
                    )
                    .mappings()
                    .first()
                )
                if member is not None:
                    pending.append((dict(member), user_id, int(stage["ordinal"]), stage_info))
    for member, user_id, level_no, stage in pending:
        # REM-002 review M-10: one participant's failure must not abort the
        # whole deadline scan (nor, via the leader-cycle exception, every
        # later scan): a deterministic error (e.g. OSError staging an
        # artifact on a full disk) would otherwise stall auto-submit for
        # EVERYONE at the deadline rush. Mirrors the per-target isolation of
        # artifacts.scan_unjudged_artifacts: log with the full traceback and
        # continue with the remaining participants.
        try:
            result = _auto_submit_one(member, user_id, level_no, stage)
        except Exception:
            log.exception(
                "auto-submit failed for user %s (level %s); continuing with the remaining participants",
                user_id,
                level_no,
            )
            continue
        if result is not None:
            count += 1
    return count


@handler("auto_submit_levels")
def auto_submit_levels(payload: dict) -> None:
    scan_and_submit()
