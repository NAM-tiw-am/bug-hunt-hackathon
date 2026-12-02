"""`seed.py --reset` must clear the append-only audit log (the live work-list, section 4).

Stale audit rows accumulate in a long-lived dev/test database (every re-seed
rewrites the app schema, but ``audit.entries`` is insert-only for the app
roles). Rows left behind by previous seeds/tests reference dead event ids and
inflate or break ``audit_verify``. The reset now clears them through a
privileged (database owner) connection because ``app_api``/``gt_admin`` hold
only INSERT/SELECT on ``audit.entries`` by design.
"""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import text


def _audit_rows(session) -> int:
    return int(session.execute(text("SELECT count(*) FROM audit.entries")).scalar_one())


def test_reset_clears_stale_audit_rows(client: TestClient):
    """A reset must leave exactly the fresh seed.completed row, chain intact."""
    from app.audit import audit_verify, audit_write
    from app.db import app_session

    # Rows from a "previous session" in scopes that a re-seed will orphan:
    # a dead event scope plus a second row in the shared global scope.
    with app_session() as s:
        audit_write(
            s,
            actor_id=None,
            actor_role="system",
            action="test.stale",
            entity_type="t",
            entity_id="1",
            request_id="r-stale-1",
            event_scope="event:dead-scope",
        )
        audit_write(
            s,
            actor_id=None,
            actor_role="system",
            action="test.stale",
            entity_type="t",
            entity_id="2",
            request_id="r-stale-2",
            event_scope="global",
        )
        before = _audit_rows(s)
    assert before >= 3, "the seeded row plus the two stale rows must be present"

    # client's seeded_db fixture already ran one reset; run another to prove
    # the clear happens on every reset, not only the first.
    from seed import main as seed_main

    seed_main(reset=True)

    with app_session() as s:
        after = _audit_rows(s)
        actions = {str(r.action) for r in s.execute(text("SELECT action FROM audit.entries")).all()}
        verify = audit_verify(s)
    assert after == 1, f"reset must clear audit.entries, found {after} rows"
    assert actions == {"seed.completed"}, f"only the fresh seed row may remain, found {actions}"
    assert verify["intact"] is True
    assert verify["entries"] == 1


def test_reset_keeps_working_without_privileged_role(monkeypatch):
    """A missing/forbidden owner role must degrade, not abort the reset."""
    from seed import _clear_audit_entries

    # The seed's privileged URL is built from DATABASE_URL_APP; point it at a
    # closed port so the owner connection fails (no pgadmin reachable).
    monkeypatch.setenv("DATABASE_URL_APP", "postgresql+psycopg://pgadmin@127.0.0.1:5999/bughunt_test")
    ran = _clear_audit_entries()
    assert ran is False
