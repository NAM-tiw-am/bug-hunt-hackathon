-- Per-stage duration (server-owned). Status: additive (expand only).
--
-- Stage start previously derived ends_at from the event-level duration_minutes
-- for every stage. A NULL here keeps that behaviour (COALESCE at start time),
-- while a value lets an organizer size an individual stage (for example a short
-- main stage) without changing the event preset.

ALTER TABLE app.stages ADD COLUMN IF NOT EXISTS duration_minutes INTEGER;