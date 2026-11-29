"""User and session prepared statements (Option A: db/queries/users.js)."""

import secrets
import time
from datetime import UTC, datetime


def now_iso() -> str:
    """Return the current UTC time in the ISO-8601 millisecond ``Z`` format."""
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _iso_from_millis(millis: float) -> str:
    """Format an absolute millisecond timestamp as an ISO-8601 ``Z`` string."""
    return datetime.fromtimestamp(millis / 1000, tz=UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _iso_to_millis(value: str) -> float:
    """Parse an ISO timestamp to milliseconds, mimicking ``new Date(x).getTime()``.

    An unparseable value yields NaN, which makes the expiry comparison false
    rather than raising, exactly like JavaScript's Date handling.
    """
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp() * 1000
    except ValueError:
        return float("nan")


def find_by_email(db, email):
    """Return the full user row for an email address, or None."""
    return db.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()


def find_by_id(db, id):
    """Return the full user row for a numeric id, or None."""
    return db.execute("SELECT * FROM users WHERE id = ?", (id,)).fetchone()


def create_user(db, email, name, password_hash, is_admin):
    """Insert a user and return its freshly loaded row."""
    cursor = db.execute(
        "INSERT INTO users (email, name, password_hash, is_admin, created_at) VALUES (?, ?, ?, ?, ?)",
        (email, name, password_hash, 1 if is_admin else 0, now_iso()),
    )
    return find_by_id(db, cursor.lastrowid)


def count_users(db):
    """Return the total number of registered users."""
    return db.execute("SELECT count(*) AS n FROM users").fetchone()["n"]


def create_session(db, user_id, ttl_seconds):
    """Create a 24-byte random session token and return the session id."""
    sid = secrets.token_hex(24)
    expires_at = _iso_from_millis(int(time.time() * 1000) + ttl_seconds * 1000)
    db.execute(
        "INSERT INTO sessions (id, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
        (sid, user_id, now_iso(), expires_at),
    )
    return sid


def find_session(db, sid):
    """Return the joined session/user row for a live session, or None.

    An expired row is purged here as well as by the login/register paths.
    """
    row = db.execute(
        "SELECT s.expires_at, u.id AS user_id, u.email, u.name, u.is_admin "
        "FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.id = ?",
        (sid,),
    ).fetchone()
    if not row:
        return None
    if _iso_to_millis(row["expires_at"]) <= time.time() * 1000:
        delete_expired_sessions(db)
        return None
    return row


def delete_session(db, sid):
    """Delete one session by id."""
    db.execute("DELETE FROM sessions WHERE id = ?", (sid,))


def delete_expired_sessions(db):
    """Delete every session whose absolute expiry has passed; return the count."""
    cursor = db.execute("DELETE FROM sessions WHERE expires_at <= ?", (now_iso(),))
    return cursor.rowcount
