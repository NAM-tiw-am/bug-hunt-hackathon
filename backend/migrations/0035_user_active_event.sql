-- 0035_user_active_event.sql: DB-4 Q3 resolution (review round 3, M3) — the
-- explicit active-event selection table.
--
-- Adds: app.participant_event_selections (user_id PK -> app.users,
-- event_id -> app.events) — the caller's explicit "serve me THIS event"
-- pointer, set only through the validated POST /v1/me/events/{id}/activate
-- route, plus the DML quartet for the app_api runtime role.
--
-- Why a dedicated table and NOT app.users.active_event_id: the participant
-- app (public origin) is the only writer of the selection, and its runtime
-- role app_api deliberately holds NO INSERT/UPDATE on app.users (the PR-74
-- ground-truth isolation revoke). The selection is participant-writable
-- state, so it lives in its own table with its own grant — the process
-- boundary stays exactly where REM-002 drew it.
--
-- Semantics (server-side validation in routers/auth.py):
--   * POST /v1/me/events/{event_id}/activate writes the row ONLY for a real
--     membership of the caller in the caller's own tenant; the resolver
--     then prefers that event when the caller has rows there.
--   * No row (every existing user) keeps the recorded D-2 fallback ordering
--     (live event first, then newest) byte-for-byte.
--   * A selection whose membership is later removed degrades to the
--     fallback (LEFT JOIN yields NULL), and deleting the event or user
--     CASCADES the row away.
--   * Cross-tenant selections are impossible by construction: the activate
--     route validates the event's tenant against the caller's Principal,
--     and every resolver WHERE already scopes e.tenant_id to the caller.
--
-- Forward-only, expand-only: a new table, no existing row rewritten. The
-- preflight-free shape is deliberate: an empty table cannot hold dirty data.
-- Idempotent: CREATE TABLE IF NOT EXISTS. Applied by scripts/migrate.sh as
-- pgadmin inside its per-file transaction (no BEGIN/COMMIT here).

CREATE TABLE IF NOT EXISTS app.participant_event_selections (
    user_id UUID NOT NULL PRIMARY KEY REFERENCES app.users (id) ON DELETE CASCADE,
    event_id UUID NOT NULL REFERENCES app.events (id) ON DELETE CASCADE,
    selected_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- The app_api runtime role reads and drives its own selections (DML quartet,
-- the 0024 convention); nothing else in the runtime grant set changes.
GRANT SELECT, INSERT, UPDATE, DELETE ON app.participant_event_selections TO app_api;
