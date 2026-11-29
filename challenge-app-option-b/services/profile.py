"""Profile payload assembly."""

from __future__ import annotations

from db.queries import stats as stats_queries
from db.queries import users as users_queries
from domain import stats as stats_domain


def build_profile(db, user_id):
    """Return account fields plus statistics scoped to the caller."""
    user = users_queries.find_by_id(db, user_id)
    if not user:
        return None
    stats = stats_queries.profile_stats(db, user_id)
    spread = stats_domain.subject_spread(stats["subjects"])
    return {
        "user": {
            "id": user["id"],
            "email": user["email"],
            "name": user["name"],
            "created_at": user["created_at"],
        },
        "stats": {
            "notes_total": stats["notes_total"],
            "comments_total": stats["comments_total"],
            "bookmarks_total": stats["bookmarks_total"],
            "subjects": spread["spread"],
            "subjects_total": spread["total"],
        },
    }
