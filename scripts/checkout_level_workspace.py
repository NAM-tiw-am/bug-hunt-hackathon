#!/usr/bin/env python3
"""Dev helper: make a level workspace reachable for participants.

This is for developer/testing work. It prepares the target level so
/level/{n}/run (workspace) opens:
- ensures repo is locked for teams
- ensures flow state exists
- marks previous levels as submitted (dev shortcut) so the pointer can advance
- sets the pointer to the target level explain
- activates the target stage and opens its window
- optionally leaves other stages as-is

It does NOT touch gt ground truth and does NOT print/write flag plaintexts.

Usage:
  docker exec -i bug-hunt-hackathon-staff-api-1 python - < scripts/checkout_level_workspace.py -- --level 2
  backend/.venv/bin/python scripts/checkout_level_workspace.py --level 2 [--event-id ...] [--email user@example.com] [--dry-run]

One-script-per-workspace wrappers:
  scripts/checkout_level2_workspace.py
  scripts/checkout_level3_workspace.py
  scripts/checkout_level4_workspace.py
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND = REPO_ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
if str(Path.cwd()) not in sys.path:
    sys.path.insert(0, str(Path.cwd()))

from app.db import app_session, uuid7  # noqa: E402
from sqlalchemy import text  # noqa: E402


def now_utc():
    return datetime.now(UTC)


def pick_event(s, event_id: str | None) -> dict:
    if event_id:
        row = (
            s.execute(
                text("SELECT id, tenant_id, name, status FROM app.events WHERE id = CAST(:e AS uuid)"),
                {"e": event_id},
            )
            .mappings()
            .first()
        )
    else:
        row = (
            s.execute(
                text(
                    "SELECT id, tenant_id, name, status FROM app.events "
                    "WHERE status IN ('live','ready','closed','finalized','configured') "
                    "ORDER BY created_at DESC LIMIT 1"
                )
            )
            .mappings()
            .first()
        )
    if not row:
        raise SystemExit("no target event found")
    return dict(row)


def ensure_repo_locks(s, event_id: str) -> int:
    opt = (
        s.execute(
            text(
                "SELECT option_key, challenge_version_id FROM app.repo_options "
                "WHERE event_id = CAST(:e AS uuid) ORDER BY option_key LIMIT 1"
            ),
            {"e": event_id},
        )
        .mappings()
        .first()
    )
    if not opt:
        return 0
    teams = (
        s.execute(text("SELECT id FROM app.teams WHERE event_id = CAST(:e AS uuid)"), {"e": event_id}).mappings().all()
    )
    locked = 0
    for t in teams:
        exists = s.execute(
            text("SELECT 1 FROM app.team_repo_choices WHERE team_id = CAST(:t AS uuid)"), {"t": str(t["id"])}
        ).first()
        if exists:
            continue
        member = s.execute(
            text(
                "SELECT user_id FROM app.team_members WHERE team_id = CAST(:t AS uuid) ORDER BY is_lead DESC, joined_at LIMIT 1"
            ),
            {"t": str(t["id"])},
        ).first()
        locker = str(member[0]) if member else None
        s.execute(
            text(
                """INSERT INTO app.team_repo_choices
            (id, event_id, team_id, option_key, challenge_version_id, locked_by, locked_at, idempotency_key, lock_source, audit_reason)
            VALUES (CAST(:id AS uuid), CAST(:e AS uuid), CAST(:t AS uuid), :k, CAST(:cv AS uuid), CAST(:lb AS uuid), :now, :idem, 'dev_seed', 'DEV-CHECKOUT auto lock')"""
            ),
            {
                "id": str(uuid7()),
                "e": event_id,
                "t": str(t["id"]),
                "k": opt["option_key"],
                "cv": str(opt["challenge_version_id"]),
                "lb": locker,
                "now": now_utc(),
                "idem": f"dev-checkout-lock-{t['id']}",
            },
        )
        locked += 1
    return locked


def ensure_flow(s, event_id: str, user_id: str) -> None:
    ptr = s.execute(
        text("SELECT 1 FROM app.participant_pointers WHERE user_id = CAST(:u AS uuid)"), {"u": user_id}
    ).first()
    if not ptr:
        s.execute(
            text(
                "INSERT INTO app.participant_pointers (id, user_id, event_id, level_no, node) VALUES (CAST(:id AS uuid), CAST(:u AS uuid), CAST(:e AS uuid), 1, 'explain') ON CONFLICT DO NOTHING"
            ),
            {"id": str(uuid7()), "u": user_id, "e": event_id},
        )
    for n in range(1, 5):
        s.execute(
            text(
                """INSERT INTO app.participant_progress (id, user_id, event_id, level_no, status)
            VALUES (CAST(:id AS uuid), CAST(:u AS uuid), CAST(:e AS uuid), :n, :st) ON CONFLICT DO NOTHING"""
            ),
            {"id": str(uuid7()), "u": user_id, "e": event_id, "n": n, "st": "available" if n == 1 else "locked"},
        )


def activate_stage(s, event_id: str, level_no: int) -> str:
    now = now_utc()
    stage = (
        s.execute(
            text(
                "SELECT id, name, status FROM app.stages WHERE event_id=CAST(:e AS uuid) AND kind='level' AND ordinal=:n"
            ),
            {"e": event_id, "n": level_no},
        )
        .mappings()
        .first()
    )
    if not stage:
        raise SystemExit(f"no level {level_no} stage found")
    # deactivate other level stages (dev convenience) so target is the active one
    s.execute(
        text(
            "UPDATE app.stages SET status='draft' WHERE event_id=CAST(:e AS uuid) AND kind='level' AND ordinal <> :n AND status='active'"
        ),
        {"e": event_id, "n": level_no},
    )
    s.execute(
        text(
            """UPDATE app.stages SET status='active',
           starts_at=COALESCE(starts_at, :start), ends_at=:end,
           started_at=COALESCE(started_at, :start)
           WHERE id=CAST(:id AS uuid)"""
        ),
        {"start": now - timedelta(minutes=5), "end": now + timedelta(hours=2), "id": str(stage["id"])},
    )
    return str(stage["id"])


def ensure_rules_accepted(s, event_id: str, user_id: str) -> None:
    ev = (
        s.execute(text("SELECT rules_version FROM app.events WHERE id=CAST(:e AS uuid)"), {"e": event_id})
        .mappings()
        .first()
    )
    if not ev:
        return
    rv = int(ev["rules_version"] or 1)
    exists = s.execute(
        text("SELECT 1 FROM app.acceptances WHERE user_id=CAST(:u AS uuid) AND rules_version=:v"),
        {"u": user_id, "v": rv},
    ).first()
    if not exists:
        s.execute(
            text(
                """INSERT INTO app.acceptances (id, user_id, rules_version, accepted_at, ip_hash)
            VALUES (CAST(:id AS uuid), CAST(:u AS uuid), :v, :now, :ip)"""
            ),
            {"id": str(uuid7()), "u": user_id, "v": rv, "now": now_utc(), "ip": "dev-checkout"},
        )


def move_participant_to_level(s, event_id: str, user_id: str, level_no: int, *, node: str = "exec") -> None:
    ensure_flow(s, event_id, user_id)
    ensure_rules_accepted(s, event_id, user_id)
    now = now_utc()
    # mark previous levels as submitted (dev shortcut) and target as available/in_progress
    for n in range(1, 5):
        if n < level_no:
            s.execute(
                text(
                    """UPDATE app.participant_progress SET status='submitted', updated_at=:now
                WHERE user_id=CAST(:u AS uuid) AND event_id=CAST(:e AS uuid) AND level_no=:n AND status NOT IN ('submitted','auto_submitted')"""
                ),
                {"u": user_id, "e": event_id, "n": n, "now": now},
            )
        elif n == level_no:
            status = "in_progress" if node == "exec" else "available"
            s.execute(
                text(
                    """UPDATE app.participant_progress SET status=:st, updated_at=:now
                WHERE user_id=CAST(:u AS uuid) AND event_id=CAST(:e AS uuid) AND level_no=:n"""
                ),
                {"u": user_id, "e": event_id, "n": n, "now": now, "st": status},
            )
        else:
            s.execute(
                text(
                    """UPDATE app.participant_progress SET status='locked', updated_at=:now
                WHERE user_id=CAST(:u AS uuid) AND event_id=CAST(:e AS uuid) AND level_no=:n"""
                ),
                {"u": user_id, "e": event_id, "n": n, "now": now},
            )
    # set pointer to target level (exec = directly in workspace)
    s.execute(
        text(
            """UPDATE app.participant_pointers SET level_no=:n, node=:node, updated_at=:now
        WHERE user_id=CAST(:u AS uuid) AND event_id=CAST(:e AS uuid)"""
        ),
        {"u": user_id, "e": event_id, "n": level_no, "now": now, "node": node},
    )


def main() -> None:
    ap = argparse.ArgumentParser(description="Make a level workspace reachable (dev).")
    ap.add_argument("--level", type=int, required=True, choices=[1, 2, 3, 4])
    ap.add_argument("--event-id", default=os.environ.get("EVENT_ID"))
    ap.add_argument("--email", help="Only move this participant (default: all participants in event)")
    ap.add_argument(
        "--node",
        choices=["explain", "exec"],
        default="exec",
        help="Pointer node: exec opens workspace directly, explain opens explain page first",
    )
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    with app_session() as s:
        event = pick_event(s, args.event_id)
        event_id = str(event["id"])
        print(f"event: {event['name']} ({event['status']}) id={event_id}")
        if event["status"] not in ("live", "ready"):
            s.execute(text("UPDATE app.events SET status='live' WHERE id=CAST(:e AS uuid)"), {"e": event_id})
            print("  event set to live")

        locks = ensure_repo_locks(s, event_id)
        print(f"repo locks added: {locks}")

        stage_id = activate_stage(s, event_id, args.level)
        print(f"activated level {args.level} stage {stage_id}")

        # select participants
        if args.email:
            users = (
                s.execute(text("SELECT id, email FROM app.users WHERE lower(email)=lower(:e)"), {"e": args.email})
                .mappings()
                .all()
            )
        else:
            users = (
                s.execute(
                    text(
                        """SELECT DISTINCT u.id, u.email FROM app.users u
                JOIN app.team_members tm ON tm.user_id=u.id
                JOIN app.teams t ON t.id=tm.team_id
                WHERE t.event_id=CAST(:e AS uuid) AND u.role='participant'"""
                    ),
                    {"e": event_id},
                )
                .mappings()
                .all()
            )
        if not users:
            raise SystemExit("no participants found")

        for u in users:
            move_participant_to_level(s, event_id, str(u["id"]), args.level, node=args.node)
        print(f"moved {len(users)} participant(s) to level {args.level} ({args.node})")

        if args.dry_run:
            s.rollback()
            print("DRY RUN - rolled back")
        else:
            s.commit()
            print("COMMITTED")
            if args.node == "exec":
                print(f"Workspace URL: /level/{args.level}/run")
            else:
                print(f"Explain URL: /level/{args.level}/explain (workspace: /level/{args.level}/run)")


if __name__ == "__main__":
    main()
