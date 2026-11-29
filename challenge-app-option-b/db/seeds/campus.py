"""Deterministic campus seed for the Marina database.

Every timestamp and every row is fixed, so hidden tests and playtests always
start from the same state. Seed account passwords are organizer-held and are
not part of this repository.
"""

import sqlite3
from datetime import datetime, timedelta

SEED_BASE = "2026-11-18T08:00:00.000Z"
NOTE_BASE = "2026-11-20T09:00:00.000Z"
COMMENT_BASE = "2026-11-21T10:00:00.000Z"


def minutes_from(base: str, n: int) -> str:
    moment = datetime.fromisoformat(base.replace("Z", "+00:00")) + timedelta(minutes=n)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


SEED_USERS = [
    {
        "email": "mira@campus.edu",
        "name": "Mira Chen",
        "password_hash": "scrypt$1f0a2b3c4d5e6f708192a3b4c5d6e7f0$828a9e0fcb9b89698283248e200586dee190495ca27d2c51d757846294b055d7",
        "is_admin": 1,
        "created_at": SEED_BASE,
    },
    {
        "email": "joel@campus.edu",
        "name": "Joel Iyer",
        "password_hash": "scrypt$0e1d2c3b4a5968778695a4b3c2d1e0f9$f56c8b07da6fa531e753a7ce5c4a6aecaf7c019682098a33230b8616796f6541",
        "is_admin": 0,
        "created_at": minutes_from(SEED_BASE, 1),
    },
    {
        "email": "priya@campus.edu",
        "name": "Priya Nair",
        "password_hash": "scrypt$11223344556677889900aabbccddeeff$0016a0d3a6f7788cd1db96f804ff5691f09431c9f4df0460fc206ab0ff6ae181",
        "is_admin": 0,
        "created_at": minutes_from(SEED_BASE, 2),
    },
]

SEED_NOTES = [
    (
        "Why B-trees beat linear scans",
        "A walk through fan-out, tree height and why range scans stay cheap on clustered indexes.",
        "databases",
        2,
    ),
    (
        "Subnetting cheatsheet",
        "Mask math for the /24 through /30 blocks with two worked host-count examples.",
        "networks",
        1,
    ),
    (
        "Quickselect in practice",
        "Median-of-three pivots, expected linear time, and where quickselect beats sorting outright.",
        "algorithms",
        3,
    ),
    (
        "TCP congestion windows",
        "Slow start, congestion avoidance and how the window grows between losses.",
        "networks",
        3,
    ),
    (
        "Normal forms without tears",
        "First to third normal form with the same four-column example rewritten at each step.",
        "databases",
        1,
    ),
    (
        "Dijkstra and negative weights",
        "Why relaxation order breaks with negative edges and when Bellman-Ford is the fix.",
        "algorithms",
        2,
    ),
    (
        "VLANS and trunk ports",
        "Tagged frames, native VLAN pitfalls and a tiny lab layout for the campus lab bench.",
        "networks",
        2,
    ),
    (
        "Indexing for range scans",
        "Composite index column order and how the planner picks between two candidate indexes.",
        "databases",
        3,
    ),
    (
        "Dynamic programming templates",
        "The two table shapes that cover most DP problems, with boundary rows filled in.",
        "algorithms",
        1,
    ),
    (
        "Container networking basics",
        "Bridge mode, port publishing and what the container sees as its own interface.",
        "systems",
        3,
    ),
    (
        "Journaling file systems",
        "Undo and redo journaling, crash windows, and what fsck actually replays.",
        "systems",
        2,
    ),
    (
        "Scheduler ticks and timeslices",
        "Round-robin fairness, tickless kernels and measuring context-switch overhead.",
        "systems",
        1,
    ),
]

SEED_COMMENTS = [
    (1, 3, "The fan-out diagram finally made tree height click for me."),
    (2, 2, "Worked example two should say /29, not /28."),
    (2, 3, "Printed this and taped it over my desk, thank you."),
    (3, 1, "Do the pivot guarantees still hold with duplicate keys?"),
    (5, 2, "Rewriting the same example per step is exactly the right way to teach this."),
    (5, 3, "Is the shipping table in the middle step in second normal form?"),
    (8, 1, "Would love the EXPLAIN output for the second candidate index."),
    (10, 1, "Port publishing vs host mode tripped up half our lab group."),
    (10, 2, "Adding the docker inspect snippet would round this out."),
]

SEED_TAGS = [
    ("exam-prep", minutes_from(SEED_BASE, 3)),
    ("lecture-notes", minutes_from(SEED_BASE, 4)),
    ("cheatsheet", minutes_from(SEED_BASE, 5)),
    ("project", minutes_from(SEED_BASE, 6)),
]

SEED_NOTE_TAGS = [
    (1, 1),
    (2, 1),
    (2, 3),
    (4, 2),
    (5, 2),
    (9, 3),
    (11, 4),
]

SEED_BOOKMARKS = [
    (1, 2, minutes_from(SEED_BASE, 10)),
    (3, 1, minutes_from(SEED_BASE, 11)),
]

SEED_NOTICES = [
    (
        "Library hours extended",
        "The engineering library stays open until midnight during exam week.",
        minutes_from(SEED_BASE, 12),
    ),
    (
        "Campus wifi maintenance",
        "Building C access points restart on Sunday between 06:00 and 07:00.",
        minutes_from(SEED_BASE, 13),
    ),
]

SEED_QUEUE = [("comment", 3, "reported by two readers", minutes_from(SEED_BASE, 14))]

SEED_OUTBOX = [
    (2, 2, 1, minutes_from(COMMENT_BASE, 30)),
    (5, 5, 1, minutes_from(COMMENT_BASE, 31)),
    (10, 8, 3, minutes_from(COMMENT_BASE, 32)),
]


def seed_if_empty(db: sqlite3.Connection) -> dict[str, bool]:
    """Insert the fixed fixture once. A non-empty users table is left alone."""
    existing = db.execute("SELECT count(*) AS n FROM users").fetchone()[0]
    if existing > 0:
        return {"seeded": False}

    for user in SEED_USERS:
        db.execute(
            "INSERT INTO users (email, name, password_hash, is_admin, created_at) VALUES (?, ?, ?, ?, ?)",
            (user["email"], user["name"], user["password_hash"], user["is_admin"], user["created_at"]),
        )

    # campus seed v4: the notes column set follows db/schema.sql. Cross-check
    # db/migrate.py 004 whenever it changes between schema versions.
    for index, note in enumerate(SEED_NOTES):
        title, body, subject, author = note
        db.execute(
            "INSERT INTO notes (title, body, subject, author_id, created_at) VALUES (?, ?, ?, ?, ?)",
            (title, body, subject, author, minutes_from(NOTE_BASE, index * 7)),
        )

    for index, comment in enumerate(SEED_COMMENTS):
        note_id, author_id, body = comment
        db.execute(
            "INSERT INTO comments (note_id, author_id, body, created_at) VALUES (?, ?, ?, ?)",
            (note_id, author_id, body, minutes_from(COMMENT_BASE, index * 3)),
        )

    for name, created_at in SEED_TAGS:
        db.execute("INSERT INTO tags (name, created_at) VALUES (?, ?)", (name, created_at))

    for note_id, tag_id in SEED_NOTE_TAGS:
        db.execute("INSERT INTO note_tags (note_id, tag_id) VALUES (?, ?)", (note_id, tag_id))

    for user_id, note_id, created_at in SEED_BOOKMARKS:
        db.execute(
            "INSERT INTO bookmarks (user_id, note_id, created_at) VALUES (?, ?, ?)",
            (user_id, note_id, created_at),
        )

    for title, body, created_at in SEED_NOTICES:
        db.execute(
            "INSERT INTO notices (title, body, created_at) VALUES (?, ?, ?)",
            (title, body, created_at),
        )

    for kind, target_id, reason, created_at in SEED_QUEUE:
        db.execute(
            "INSERT INTO moderation_queue (kind, target_id, reason, status, created_at) VALUES (?, ?, ?, 'open', ?)",
            (kind, target_id, reason, created_at),
        )

    # Three pending rows so the digest worker has work on a fresh database.
    for note_id, comment_id, recipient_id, created_at in SEED_OUTBOX:
        db.execute(
            "INSERT INTO outbox (note_id, comment_id, recipient_id, created_at) VALUES (?, ?, ?, ?)",
            (note_id, comment_id, recipient_id, created_at),
        )

    return {"seeded": True}
