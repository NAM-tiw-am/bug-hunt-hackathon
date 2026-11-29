"""Prepared-statement query modules for the Marina SQLite database.

Each module owns the SQL for one table group and mirrors the Option A
``db/queries/*.js`` files one for one, including their local ``now_iso``
helper. Connections are provided by ``db.client.open_db`` with
``sqlite3.Row`` as the row factory, so every ``fetchone``/``fetchall`` result
supports mapping-style access such as ``row["id"]`` while remaining a plain
row-shaped object.
"""
