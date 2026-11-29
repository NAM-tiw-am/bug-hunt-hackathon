"""Admin overview prepared statements (Option A: db/queries/admin.js)."""


def count_pending_outbox(db):
    """Return the platform-wide count of unprocessed outbox rows."""
    return db.execute("SELECT count(*) AS n FROM outbox WHERE processed_at IS NULL").fetchone()["n"]


def list_notices(db):
    """Return the ten newest notices with only the fields the overview shows."""
    return db.execute("SELECT id, title, body, created_at FROM notices ORDER BY id DESC LIMIT 10").fetchall()


def list_digest(db):
    """Return the ten newest digests projected to the overview's four fields."""
    return db.execute(
        "SELECT recipient_id, note_title, comment_count, period_end FROM digests ORDER BY id DESC LIMIT 10"
    ).fetchall()


def list_open_moderation(db):
    """Return every open moderation queue row, newest first, with no limit."""
    return db.execute("SELECT * FROM moderation_queue WHERE status = 'open' ORDER BY id DESC").fetchall()
