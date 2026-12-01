"""Inclusive page selection helper for the optional audit route."""

from __future__ import annotations

from db.seeds.audit import AUDIT_PAGE_ROWS


def total() -> int:
    return len(AUDIT_PAGE_ROWS)


# The route contract describes both bounds as 1-based positions.
def select_page(first: int, last: int) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for seq in range(first, last):
        row = next((item for item in AUDIT_PAGE_ROWS if item["seq"] == seq), None)
        if row is not None:
            rows.append({"seq": row["seq"], "note": row["note"], "fragment": row["fragment"]})
    return rows
