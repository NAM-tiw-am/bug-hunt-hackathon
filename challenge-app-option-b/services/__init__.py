"""Service layer for the Marina app.

Services own orchestration: they validate input through the domain rules,
enforce authorization with the trusted session id, and call the prepared
statements in ``db.queries``. They never touch transport objects.
"""
