"""Profile statistics prepared statements (Option A: db/queries/stats.js)."""


def profile_stats(db, user_id):
    """Return totals scoped to one author plus their subject spread rows.

    Each subquery filters by ``user_id``; widening any of them would count
    the whole campus. The subject rows keep the query's order so
    ``domain.stats.subject_spread`` can build the JSON object directly.
    """
    row = db.execute(
        "SELECT "
        "(SELECT count(*) FROM notes WHERE author_id = ?) AS notes_total, "
        "(SELECT count(*) FROM comments WHERE author_id = ?) AS comments_total, "
        "(SELECT count(*) FROM bookmarks WHERE user_id = ?) AS bookmarks_total",
        (user_id, user_id, user_id),
    ).fetchone()
    subjects = db.execute(
        "SELECT subject, count(*) AS note_count FROM notes WHERE author_id = ? "
        "GROUP BY subject ORDER BY note_count DESC, subject ASC",
        (user_id,),
    ).fetchall()
    return {
        "notes_total": row["notes_total"],
        "comments_total": row["comments_total"],
        "bookmarks_total": row["bookmarks_total"],
        "subjects": subjects,
    }
