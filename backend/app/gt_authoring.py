"""GT authoring domain helpers and the two-session write boundary (REM-002 Wave 2).

GT authoring is the staff-only act of writing the answer key (``gt`` schema:
bugs, locations, aliases, flags). The HTTP surface lives in
``app/routers/admin_gt.py`` (mounted only in the staff app); this module holds
the non-HTTP authoring primitives those endpoints share. It was moved VERBATIM
out of ``routers/admin.py`` in Wave 2 — a functional move, no semantics change.

Two-session transaction boundary (REM-002 spec §5.4) — SERIALIZED, NOT ATOMIC:

    with _editable_challenge_lock(challenge_id, tenant_id), gt_session() as gts:
        ... gt-schema writes + audit_write(gts, ...) ...

``_editable_challenge_lock`` opens an APPLICATION session (``app_session``,
app-schema credential) and holds ``SELECT ... FOR UPDATE`` on
``app.challenge_versions`` while the caller writes ground truth through a
SEPARATE ``gt_session`` (GT-schema credential). The app-session row lock
serializes GT authoring against challenge freeze/publish and against
concurrent authors (the flag TOCTOU fix, F-C-07); the GT transaction then
commits independently. Two independent SQL sessions are NOT one atomic
transaction: the lock is released when the app session closes, and either
transaction can commit or roll back without the other. This boundary is
deliberate (spec §5.4: design the session boundary explicitly, never pretend
two independent SQL sessions are one atomic transaction) — it keeps the
app-schema lock on the app credential and the GT writes behind the GT
credential instead of a cross-schema 2PC. Do not widen it silently.

Controls preserved unchanged from the pre-split ``routers/admin.py``:

- Step-up + organizer auth: every authoring endpoint is declared with
  ``Depends(step_up_verified)`` (organizer role + fresh step-up) in
  ``routers/admin_gt.py``.
- Freeze rules: ``_editable_challenge_lock`` refuses writes with
  ``GROUND_TRUTH_LOCKED`` unless the challenge version status is ``draft`` or
  ``reviewed``; sealed/published versions are frozen answer keys.
- Tenant scoping (REM-001): ``require_challenge_in_tenant`` resolves the
  challenge inside the caller's tenant on the app session BEFORE any lock or
  GT write; cross-tenant ids fail as non-enumerating 404s.
- Audit: every GT mutation writes an ``audit.entries`` row ON THE GT SESSION
  (``audit_write(gts, ...)``) so the audit trail commits with the GT write it
  describes.

Wave 3 swaps the credential behind ``gt_session`` to the narrowly scoped
``gt_author`` role (SELECT/INSERT/UPDATE on the gt tables only — no DELETE,
TRUNCATE or CREATE).
"""

from __future__ import annotations

import hashlib
from contextlib import contextmanager

from sqlalchemy import text

from .db import app_session
from .errors import ApiError
from .tenancy import require_challenge_in_tenant


def _compute_anchor_hash(file_path: str, line_start: int, line_end: int) -> str:
    """Stable canonical anchor for a GT location (REM-008).

    The anchor is sha256 of ``file_path|line_start|line_end`` so a frozen bug
    can be re-validated against the same canonical coordinates after a
    challenge revision. The full source-context hash (surrounding lines) is a
    future refinement tracked in REM-008 step 3.
    """
    material = f"{file_path}|{int(line_start)}|{int(line_end)}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


@contextmanager
def _editable_challenge_lock(challenge_id: str, tenant_id: str | None):
    """Hold the challenge row lock until the isolated ground-truth write completes.

    Tenant-scoped (REM-001): the challenge must belong to the caller's tenant
    or this raises a non-enumerating 404 before any GT write.
    """
    with app_session() as s:
        require_challenge_in_tenant(s, challenge_id, tenant_id)  # REM-001 tenant scope
        challenge = s.execute(
            text("SELECT status FROM app.challenge_versions WHERE id = CAST(:c AS uuid) FOR UPDATE"),
            {"c": challenge_id},
        ).first()
        if challenge is None:
            raise ApiError("NOT_FOUND")
        if challenge[0] not in ("draft", "reviewed"):
            raise ApiError("GROUND_TRUTH_LOCKED")
        yield
