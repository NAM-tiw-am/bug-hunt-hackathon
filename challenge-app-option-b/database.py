"""Compatibility facade for the marina challenge version.

The backend tests that seed the participant tree hard-code this path, so the
database symbols stay importable from the tree root.
"""

from db.client import close_db, open_db, reset_db_for_test
from db.migrate import MIGRATIONS, init_schema

__all__ = ["MIGRATIONS", "close_db", "init_schema", "open_db", "reset_db_for_test"]
