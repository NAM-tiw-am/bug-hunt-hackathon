#!/usr/bin/env python3
"""Seed realistic dev/demo data so participant pages render with content.

What this does (idempotent):
- locks a repo option for teams that have no choice (fixes "workspace unable to open")
- initializes participant flow state for participants missing it
- fixes active-stage started_at when missing
- inserts sample Level 1 submissions for teams (so /app/submissions has data)
- inserts score ledger entries + a leaderboard snapshot for Level 1
- optionally releases Level 1 results so /app/results and /app/leaderboard show data

It targets one event (default: latest live/ready event). It never touches gt
ground-truth tables and never prints or writes flag plaintexts.

Usage:
  # from repo root (local venv)
  backend/.venv/bin/python scripts/seed_dev_work_data.py

  # inside docker container
  docker exec -i bug-hunt-hackathon-staff-api-1 python - < scripts/seed_dev_work_data.py

  # release level 1 results too (dev only)
  ... seed_dev_work_data.py --release

Flags:
  --event-id <uuid>   target event (default: latest live/ready/closed/finalized)
  --release           mark Level 1 released+published so results/leaderboard show
  --dry-run           print actions without committing
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND = REPO_ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
# container layout: /app is the working dir and holds the app package
if str(Path.cwd()) not in sys.path:
    sys.path.insert(0, str(Path.cwd()))

from app.config import settings  # noqa: E402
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


def ensure_repo_locks(s, event: dict, option_key: str = "A") -> int:
    event_id = str(event["id"])
    opt = (
        s.execute(
            text(
                "SELECT option_key, challenge_version_id, label FROM app.repo_options "
                "WHERE event_id = CAST(:e AS uuid) AND option_key = :k"
            ),
            {"e": event_id, "k": option_key},
        )
        .mappings()
        .first()
    )
    if not opt:
        raise SystemExit(f"no repo option {option_key!r} for event")
    teams = (
        s.execute(
            text("SELECT id, name FROM app.teams WHERE event_id = CAST(:e AS uuid) ORDER BY created_at"),
            {"e": event_id},
        )
        .mappings()
        .all()
    )
    locked = 0
    for t in teams:
        exists = s.execute(
            text("SELECT 1 FROM app.team_repo_choices WHERE team_id = CAST(:t AS uuid)"),
            {"t": str(t["id"])},
        ).first()
        if exists:
            continue
        # pick a lead as locker (or any member)
        member = s.execute(
            text(
                "SELECT user_id FROM app.team_members WHERE team_id = CAST(:t AS uuid) "
                "ORDER BY is_lead DESC, joined_at LIMIT 1"
            ),
            {"t": str(t["id"])},
        ).first()
        locker = str(member[0]) if member else None
        s.execute(
            text(
                "INSERT INTO app.team_repo_choices "
                "(id, event_id, team_id, option_key, challenge_version_id, locked_by, locked_at, idempotency_key, lock_source, audit_reason) "
                "VALUES (CAST(:id AS uuid), CAST(:e AS uuid), CAST(:t AS uuid), :k, CAST(:cv AS uuid), "
                "CAST(:lb AS uuid), :now, :idem, 'dev_seed', 'DEV-SEED auto lock for developer work')"
            ),
            {
                "id": str(uuid7()),
                "e": event_id,
                "t": str(t["id"]),
                "k": option_key,
                "cv": str(opt["challenge_version_id"]),
                "lb": locker,
                "now": now_utc(),
                "idem": f"dev-seed-lock-{t['id']}",
            },
        )
        locked += 1
        print(f"  locked repo {option_key} for team {t['name']}")
    return locked


def ensure_flow_state(s, event: dict) -> int:
    event_id = str(event["id"])
    # participants who are members of teams in this event
    members = (
        s.execute(
            text(
                "SELECT tm.user_id, tm.team_id FROM app.team_members tm "
                "JOIN app.teams t ON t.id = tm.team_id WHERE t.event_id = CAST(:e AS uuid)"
            ),
            {"e": event_id},
        )
        .mappings()
        .all()
    )
    created = 0
    for m in members:
        uid = str(m["user_id"])
        ptr = s.execute(
            text("SELECT 1 FROM app.participant_pointers WHERE user_id = CAST(:u AS uuid)"),
            {"u": uid},
        ).first()
        if not ptr:
            s.execute(
                text(
                    "INSERT INTO app.participant_pointers (id, user_id, event_id, level_no, node) "
                    "VALUES (CAST(:id AS uuid), CAST(:u AS uuid), CAST(:e AS uuid), 1, 'explain') "
                    "ON CONFLICT DO NOTHING"
                ),
                {"id": str(uuid7()), "u": uid, "e": event_id},
            )
            for n in range(1, 5):
                status = "available" if n == 1 else "locked"
                s.execute(
                    text(
                        "INSERT INTO app.participant_progress (id, user_id, event_id, level_no, status) "
                        "VALUES (CAST(:id AS uuid), CAST(:u AS uuid), CAST(:e AS uuid), :n, :st) "
                        "ON CONFLICT DO NOTHING"
                    ),
                    {"id": str(uuid7()), "u": uid, "e": event_id, "n": n, "st": status},
                )
            created += 1
    return created


def fix_active_stage_times(s, event: dict) -> int:
    """Ensure active stages have started_at set (keeps started_at/starts_at coherent enough)."""
    event_id = str(event["id"])
    rows = (
        s.execute(
            text(
                "SELECT id, name, started_at, starts_at FROM app.stages "
                "WHERE event_id = CAST(:e AS uuid) AND status = 'active'"
            ),
            {"e": event_id},
        )
        .mappings()
        .all()
    )
    fixed = 0
    for r in rows:
        if r["started_at"] is None:
            s.execute(
                text("UPDATE app.stages SET started_at = :now WHERE id = CAST(:id AS uuid)"),
                {"now": r["starts_at"] or now_utc(), "id": str(r["id"])},
            )
            fixed += 1
            print(f"  fixed started_at for active stage {r['name']}")
    return fixed


def _receipt(n: int) -> str:
    return f"DV{n:06d}"[:10]


def ensure_submissions(s, event: dict) -> int:
    """Create a couple of sample Level 1 submissions per team so /app/submissions has data."""
    event_id = str(event["id"])
    tenant_id = str(event["tenant_id"])
    stage = (
        s.execute(
            text("SELECT id, name FROM app.stages WHERE event_id = CAST(:e AS uuid) AND kind='level' AND ordinal=1"),
            {"e": event_id},
        )
        .mappings()
        .first()
    )
    if not stage:
        print("  no level 1 stage found; skipping submissions")
        return 0
    stage_id = str(stage["id"])
    teams = (
        s.execute(
            text("SELECT id, name FROM app.teams WHERE event_id = CAST(:e AS uuid) ORDER BY created_at"),
            {"e": event_id},
        )
        .mappings()
        .all()
    )

    # pick a challenge_version for the team's locked option (fallback to any published)
    inserted = 0
    seq = int(
        s.execute(
            text(
                "SELECT COALESCE(MAX(CAST(SUBSTRING(receipt_code FROM 3) AS int)), 0) FROM app.submissions WHERE receipt_code LIKE 'DV%'"
            )
        ).scalar()
        or 0
    )

    for t in teams:
        team_id = str(t["id"])
        choice = (
            s.execute(
                text(
                    "SELECT challenge_version_id, option_key FROM app.team_repo_choices WHERE team_id = CAST(:t AS uuid)"
                ),
                {"t": team_id},
            )
            .mappings()
            .first()
        )
        if choice:
            cv_id = str(choice["challenge_version_id"])
        else:
            cv = s.execute(
                text(
                    "SELECT id FROM app.challenge_versions WHERE event_id = CAST(:e AS uuid) ORDER BY created_at LIMIT 1"
                ),
                {"e": event_id},
            ).first()
            if not cv:
                continue
            cv_id = str(cv[0])
        members = (
            s.execute(
                text(
                    "SELECT u.id, u.name FROM app.team_members tm JOIN app.users u ON u.id=tm.user_id "
                    "WHERE tm.team_id = CAST(:t AS uuid) ORDER BY tm.is_lead DESC, tm.joined_at"
                ),
                {"t": team_id},
            )
            .mappings()
            .all()
        )
        if not members:
            continue
        author = members[0]
        # two sample submissions per team
        samples = [
            {
                "title": "Missing input validation on note creation",
                "file_path": "backend/app/routes/notes.py",
                "line_start": 42,
                "line_end": 58,
                "category": "input_validation",
                "status": "matched_auto",
                "eval_state": "SCORED",
                "matched": "L1-DEV-01",
                "points": 25.0,
                "feedback_released": True,
                "note": "dev-seed sample",
            },
            {
                "title": "Session token not invalidated on logout",
                "file_path": "backend/app/routes/auth.py",
                "line_start": 88,
                "line_end": 103,
                "category": "auth_session",
                "status": "received",
                "eval_state": "RECEIVED",
                "matched": None,
                "points": 0.0,
                "feedback_released": False,
                "note": "dev-seed sample",
            },
        ]
        for i, sample in enumerate(samples, start=1):
            idem = f"dev-seed-sub-{team_id}-l1-{i}"
            exists = s.execute(
                text("SELECT id FROM app.submissions WHERE author_id = CAST(:a AS uuid) AND idempotency_key = :k"),
                {"a": str(author["id"]), "k": idem},
            ).first()
            if exists:
                continue
            seq += 1
            sub_id = str(uuid7())
            receipt = _receipt(seq)
            payload = {
                "kind": "level_report",
                "level_no": 1,
                "title": sample["title"],
                "file_path": sample["file_path"],
                "line_start": sample["line_start"],
                "line_end": sample["line_end"],
                "category": sample["category"],
                "seeded": True,
                "seed_note": sample["note"],
            }
            payload_hash = uuid.uuid5(uuid.NAMESPACE_URL, json.dumps(payload, sort_keys=True)).hex
            s.execute(
                text(
                    "INSERT INTO app.submissions ("
                    "id, tenant_id, event_id, stage_id, challenge_version_id, team_id, author_id, kind, "
                    "idempotency_key, payload, payload_hash, status, receipt_code, title, file_path, line_start, line_end, "
                    "category, flag_code, received_at, feedback_released, matched_bug_code, points_visible, evaluation_state, evaluation_error"
                    ") VALUES ("
                    "CAST(:id AS uuid), CAST(:tenant AS uuid), CAST(:event AS uuid), CAST(:stage AS uuid), CAST(:cv AS uuid), "
                    "CAST(:team AS uuid), CAST(:author AS uuid), 'level_report', :idem, CAST(:payload AS jsonb), :phash, :status, :receipt, "
                    ":title, :fpath, :ls, :le, :cat, NULL, :now, :fb, :matched, :pts, :estate, NULL)"
                ),
                {
                    "id": sub_id,
                    "tenant": tenant_id,
                    "event": event_id,
                    "stage": stage_id,
                    "cv": cv_id,
                    "team": team_id,
                    "author": str(author["id"]),
                    "idem": idem,
                    "payload": json.dumps(payload),
                    "phash": payload_hash,
                    "status": sample["status"],
                    "receipt": receipt,
                    "title": sample["title"],
                    "fpath": sample["file_path"],
                    "ls": sample["line_start"],
                    "le": sample["line_end"],
                    "cat": sample["category"],
                    "now": now_utc(),
                    "fb": sample["feedback_released"],
                    "matched": sample["matched"],
                    "pts": sample["points"],
                    "estate": sample["eval_state"],
                },
            )
            inserted += 1
            print(f"  submission {receipt} for team {t['name']}: {sample['title']}")
    return inserted


def ensure_scores_and_snapshot(s, event: dict, release: bool) -> None:
    event_id = str(event["id"])
    tenant_id = str(event["tenant_id"])
    stage = (
        s.execute(
            text(
                "SELECT id, name, status, results_published_at FROM app.stages "
                "WHERE event_id = CAST(:e AS uuid) AND kind='level' AND ordinal=1"
            ),
            {"e": event_id},
        )
        .mappings()
        .first()
    )
    if not stage:
        print("  no level 1 stage; skipping scores")
        return
    stage_id = str(stage["id"])

    teams = (
        s.execute(
            text("SELECT id, name FROM app.teams WHERE event_id = CAST(:e AS uuid) ORDER BY created_at"),
            {"e": event_id},
        )
        .mappings()
        .all()
    )

    # Add ledger entries for matched submissions that don't have a ledger entry yet
    for t in teams:
        team_id = str(t["id"])
        subs = (
            s.execute(
                text(
                    "SELECT id, points_visible, matched_bug_code FROM app.submissions "
                    "WHERE team_id = CAST(:t AS uuid) AND stage_id = CAST(:s AS uuid) AND status = 'matched_auto'"
                ),
                {"t": team_id, "s": stage_id},
            )
            .mappings()
            .all()
        )
        for sub in subs:
            existing = s.execute(
                text(
                    "SELECT 1 FROM app.score_ledger_entries WHERE submission_id = CAST(:sid AS uuid) AND kind='award'"
                ),
                {"sid": str(sub["id"])},
            ).first()
            if existing:
                continue
            entry_id = str(uuid7())
            points = float(sub["points_visible"] or 25.0)
            s.execute(
                text(
                    "INSERT INTO app.score_ledger_entries ("
                    "id, tenant_id, event_id, stage_id, team_id, submission_id, award_unit_id, component, kind, "
                    "points, reason_code, actor_id, reverses_entry_id, note, category"
                    ") VALUES ("
                    "CAST(:id AS uuid), CAST(:tenant AS uuid), CAST(:event AS uuid), CAST(:stage AS uuid), CAST(:team AS uuid), "
                    "CAST(:sub AS uuid), :award, 'functional_test', 'award', :points, :reason, NULL, NULL, :note, :cat)"
                ),
                {
                    "id": entry_id,
                    "tenant": tenant_id,
                    "event": event_id,
                    "stage": stage_id,
                    "team": team_id,
                    "sub": str(sub["id"]),
                    "award": f"dev:{sub['matched_bug_code'] or 'L1-DEV-01'}",
                    "points": points,
                    "reason": "DEV_SEED_MATCH",
                    "note": "dev seed score for developer work",
                    "cat": "functional_test",
                },
            )
            print(f"  ledger entry +{points} for team {t['name']}")

    # Build snapshot payload from ledger
    totals = (
        s.execute(
            text(
                "SELECT l.team_id, t.name AS team_name, COALESCE(SUM(l.points),0) AS total "
                "FROM app.score_ledger_entries l JOIN app.teams t ON t.id = l.team_id "
                "WHERE l.stage_id = CAST(:s AS uuid) GROUP BY l.team_id, t.name ORDER BY total DESC, t.name"
            ),
            {"s": stage_id},
        )
        .mappings()
        .all()
    )

    # also include teams with zero score
    all_teams = (
        s.execute(
            text("SELECT id, name FROM app.teams WHERE event_id = CAST(:e AS uuid) ORDER BY name"),
            {"e": event_id},
        )
        .mappings()
        .all()
    )
    totals_by_id = {str(r["team_id"]): float(r["total"]) for r in totals}
    rows_payload = []
    ranked = sorted(all_teams, key=lambda x: (-totals_by_id.get(str(x["id"]), 0.0), x["name"]))
    for rank, t in enumerate(ranked, start=1):
        rows_payload.append(
            {
                "rank": rank,
                "team_id": str(t["id"]),
                "team_name": t["name"],
                "score": totals_by_id.get(str(t["id"]), 0.0),
                "invalid_reports": 0,
                "last_accepted_at": now_utc().isoformat(),
            }
        )
    payload = {
        "stage_id": stage_id,
        "event_id": event_id,
        "rows": rows_payload,
        "generated_at": now_utc().isoformat(),
    }

    # insert snapshot if none exists for this stage
    existing_snap = s.execute(
        text("SELECT id FROM app.leaderboard_snapshots WHERE stage_id = CAST(:s AS uuid) LIMIT 1"),
        {"s": stage_id},
    ).first()
    if not existing_snap:
        # get next version
        current = s.execute(
            text("SELECT COALESCE(MAX(version), 0) FROM app.leaderboard_snapshots WHERE stage_id = CAST(:s AS uuid)"),
            {"s": stage_id},
        ).scalar_one()
        version = int(current) + 1
        s.execute(
            text(
                "INSERT INTO app.leaderboard_snapshots (id, event_id, stage_id, version, payload, visibility, created_at) "
                "VALUES (CAST(:id AS uuid), CAST(:e AS uuid), CAST(:s AS uuid), :v, CAST(:p AS jsonb), 'public', :now)"
            ),
            {
                "id": str(uuid.uuid4()),
                "e": event_id,
                "s": stage_id,
                "v": version,
                "p": json.dumps(payload),
                "now": now_utc(),
            },
        )
        print(f"  leaderboard snapshot v{version} created ({len(rows_payload)} teams)")
    else:
        print("  leaderboard snapshot already exists")

    if release:
        s.execute(
            text(
                "UPDATE app.stages SET status='released', results_published_at = COALESCE(results_published_at, :now), "
                "ended_at = COALESCE(ended_at, :now) "
                "WHERE id = CAST(:s AS uuid)"
            ),
            {"s": stage_id, "now": now_utc()},
        )
        # also mark submissions feedback released
        s.execute(
            text(
                "UPDATE app.submissions SET feedback_released = true "
                "WHERE stage_id = CAST(:s AS uuid) AND status IN ('matched_auto','accepted','decided')"
            ),
            {"s": stage_id},
        )
        print("  Level 1 marked released + results published (leaderboard/results will show)")
    else:
        print("  (results not released; pass --release to publish Level 1 results/leaderboard)")


def repair_flow_pointers(s, event: dict) -> int:
    """Reset participants auto-advanced past L1 due to a misconfigured window."""
    event_id = str(event["id"])
    users = (
        s.execute(
            text("""
        SELECT p.user_id FROM app.participant_pointers p
        WHERE p.event_id = CAST(:e AS uuid) AND p.level_no > 1
          AND NOT EXISTS (
            SELECT 1 FROM app.participant_progress prog
            WHERE prog.user_id = p.user_id AND prog.event_id = p.event_id
              AND prog.level_no = 1 AND prog.submission_id IS NOT NULL
          )
    """),
            {"e": event_id},
        )
        .scalars()
        .all()
    )
    for uid in users:
        s.execute(
            text(
                "UPDATE app.participant_pointers SET level_no=1, node='explain', updated_at=now() WHERE user_id=CAST(:u AS uuid) AND event_id=CAST(:e AS uuid)"
            ),
            {"u": str(uid), "e": event_id},
        )
        s.execute(
            text(
                "UPDATE app.participant_progress SET status='available', submission_id=NULL, submitted_at=NULL, updated_at=now() WHERE user_id=CAST(:u AS uuid) AND event_id=CAST(:e AS uuid) AND level_no=1"
            ),
            {"u": str(uid), "e": event_id},
        )
        s.execute(
            text(
                "UPDATE app.participant_progress SET status='locked', submission_id=NULL, submitted_at=NULL, updated_at=now() WHERE user_id=CAST(:u AS uuid) AND event_id=CAST(:e AS uuid) AND level_no>1"
            ),
            {"u": str(uid), "e": event_id},
        )
    if users:
        print(f"  repaired {len(users)} participant pointers -> L1/explain")
    return len(users)


def ensure_active_window_open(s, event: dict) -> int:
    """If active stage window is in the past, open a dev window now."""
    from datetime import timedelta

    event_id = str(event["id"])
    now = now_utc()
    rows = (
        s.execute(
            text("SELECT id, name, ends_at FROM app.stages WHERE event_id=CAST(:e AS uuid) AND status='active'"),
            {"e": event_id},
        )
        .mappings()
        .all()
    )
    fixed = 0
    for r in rows:
        if r["ends_at"] is None or r["ends_at"] < now:
            s.execute(
                text(
                    "UPDATE app.stages SET starts_at=:start, ends_at=:end, started_at=COALESCE(started_at,:start) WHERE id=CAST(:id AS uuid)"
                ),
                {"start": now - timedelta(minutes=5), "end": now + timedelta(hours=2), "id": str(r["id"])},
            )
            fixed += 1
            print(f"  opened window for active stage {r['name']}")
    return fixed


def main() -> None:
    ap = argparse.ArgumentParser(description="Seed dev/demo data for participant pages.")
    ap.add_argument("--event-id", default=os.environ.get("EVENT_ID"))
    ap.add_argument("--release", action="store_true", help="Release Level 1 results (shows results/leaderboard)")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    # Dev/demo only: inserting fabricated submissions + append-only score-ledger
    # rows and publishing results must never run against a production event.
    if settings.environment.strip().lower() == "production":
        raise SystemExit("refusing: seed_dev_work_data is dev/demo only; ENVIRONMENT=production is a hard stop")

    with app_session() as s:
        event = pick_event(s, args.event_id)
        print(f"event: {event['name']} ({event['status']}) id={event['id']}")

        nlock = ensure_repo_locks(s, event, option_key="A")
        print(f"repo locks added: {nlock}")

        nflow = ensure_flow_state(s, event)
        print(f"flow states initialized: {nflow}")

        nfix = fix_active_stage_times(s, event)
        nwin = ensure_active_window_open(s, event)
        nrepair = repair_flow_pointers(s, event)
        print(f"stage time fixes: {nfix}, window fixes: {nwin}, pointer repairs: {nrepair}")

        nsub = ensure_submissions(s, event)
        print(f"submissions inserted: {nsub}")

        ensure_scores_and_snapshot(s, event, release=args.release)

        if args.dry_run:
            s.rollback()
            print("DRY RUN - rolled back")
        else:
            s.commit()
            print("COMMITTED")


if __name__ == "__main__":
    main()
