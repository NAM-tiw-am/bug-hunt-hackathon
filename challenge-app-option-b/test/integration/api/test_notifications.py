"""Digest worker tests (Option A: test/integration/api/notifications.test.js)."""

from __future__ import annotations

import pytest
from db.queries import outbox as outbox_queries
from workers.digest import run_once

from test.helpers.db import open_db
from test.helpers.http import register_user, start_app


def _pending_rows() -> list[tuple[int, str | None]]:
    db = open_db()
    rows = db.execute("SELECT id, processed_at FROM outbox WHERE processed_at IS NULL ORDER BY id").fetchall()
    return [(row["id"], row["processed_at"]) for row in rows]


def test_a_comment_notification_reaches_the_digest_with_its_recipient() -> None:
    """A comment on note 2 enqueues one row naming Mira and lands in her digest."""
    app = start_app()
    try:
        account = register_user(app)
        # Note 2 is authored by seeded user 1 (Mira); the commenter is someone
        # else, so the outbox row must name Mira as the recipient.
        posted = app.call("POST", "/api/comments", cookie=account["cookie"], body={"note_id": 2, "body": "digest me"})
        assert posted.status == 201
        comment_id = posted.body["comment"]["id"]

        db = open_db()
        rows = db.execute("SELECT * FROM outbox WHERE comment_id = ?", (comment_id,)).fetchall()
        assert len(rows) == 1, "exactly one outbox row per comment notification"
        assert rows[0]["recipient_id"] is not None, "the outbox row carries its recipient"

        summary = run_once(db)
        assert summary["processed"] >= 4, "seeded rows plus the new one are processed"
        mira_note_two = db.execute(
            "SELECT comment_count FROM digests WHERE recipient_id = 1 AND note_title = 'Subnetting cheatsheet'"
        ).fetchall()
        assert len(mira_note_two) == 1, "one digest entry per note"
        assert mira_note_two[0]["comment_count"] == 2, "seeded row plus the new comment"
    finally:
        app.close()


def test_run_once_leaves_no_valid_row_behind() -> None:
    """A fresh seed has three valid pending rows and produces three digests."""
    app = start_app()
    try:
        db = open_db()
        before = db.execute(
            "SELECT count(*) AS n FROM outbox WHERE processed_at IS NULL AND recipient_id IS NOT NULL"
        ).fetchone()["n"]
        assert before == 3, "the campus seed ships three valid pending rows"
        run_once(db)
        after = db.execute(
            "SELECT count(*) AS n FROM outbox WHERE processed_at IS NULL AND recipient_id IS NOT NULL"
        ).fetchone()["n"]
        assert after == 0, "every valid row is processed exactly once"
        digests = db.execute("SELECT count(*) AS n FROM digests").fetchone()["n"]
        assert digests == 3
    finally:
        app.close()


def test_a_failure_before_commit_leaves_no_digests_and_no_processed_marks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failure in mark_processed rolls back digests and processed marks."""
    app = start_app()
    try:
        db = open_db()
        before_digests = db.execute("SELECT count(*) AS n FROM digests").fetchone()["n"]
        before_pending = _pending_rows()
        assert len(before_pending) == 3, "three seeded rows are pending"

        def explode(connection: object, ids: list[int]) -> None:
            raise RuntimeError("simulated failure before COMMIT")

        original = outbox_queries.mark_processed
        monkeypatch.setattr(outbox_queries, "mark_processed", explode)
        with pytest.raises(RuntimeError, match="simulated failure before COMMIT"):
            run_once(db)
        monkeypatch.setattr(outbox_queries, "mark_processed", original)

        assert db.execute("SELECT count(*) AS n FROM digests").fetchone()["n"] == before_digests, (
            "the rollback leaves no digest rows behind"
        )
        assert _pending_rows() == before_pending, "processed_at is unchanged after the rollback"

        summary = run_once(db)
        assert summary["processed"] == 3, "the next run still sees the same pending rows"
        assert db.execute("SELECT count(*) AS n FROM digests").fetchone()["n"] == before_digests + 3
    finally:
        app.close()
