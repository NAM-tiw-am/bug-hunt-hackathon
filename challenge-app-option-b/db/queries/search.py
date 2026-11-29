"""Search prepared statement (Option A: db/queries/search.js)."""

from domain.pagination import resolve_sort


def search_notes(db, pattern, subject, sort, order, limit):
    """Search note titles and bodies with an escaped LIKE pattern.

    The escaped pattern is built by ``domain.search.build_like_pattern`` and
    arrives as an opaque bound parameter. The ORDER BY fragment comes only
    from ``resolve_sort``'s whitelist output.
    """
    resolved = resolve_sort(sort, order)
    column = resolved["column"]
    direction = resolved["direction"]
    params = [pattern, pattern]
    sql = (
        "SELECT n.*, u.name AS author_name "
        "FROM notes n LEFT JOIN users u ON u.id = n.author_id "
        "WHERE (n.title LIKE ? ESCAPE '\\' OR n.body LIKE ? ESCAPE '\\')"
    )
    if subject:
        sql += " AND n.subject = ?"
        params.append(subject)
    sql += f" ORDER BY {column} {direction}, n.id ASC LIMIT ?"
    params.append(limit)
    return db.execute(sql, params).fetchall()
