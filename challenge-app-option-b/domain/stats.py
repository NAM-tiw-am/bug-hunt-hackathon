"""Subject spread formatting for the profile page.

Query rows arrive as ``{subject, note_count}``. The spread keeps the query
order and adds up the counts; it does no sorting or renaming.
"""

from __future__ import annotations


def subject_spread(rows: list) -> dict:
    spread = {}
    total = 0
    for row in rows:
        spread[row["subject"]] = row["note_count"]
        total += row["note_count"]
    return {"spread": spread, "total": total}
