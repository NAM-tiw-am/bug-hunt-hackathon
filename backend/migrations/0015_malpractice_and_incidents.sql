-- 0015_malpractice_and_incidents.sql: incident tracking and human-confirmed penalties.
CREATE TABLE IF NOT EXISTS app.incidents (
    id UUID PRIMARY KEY,
    event_id UUID NOT NULL REFERENCES app.events(id),
    stage_id UUID REFERENCES app.stages(id),
    team_id UUID NOT NULL REFERENCES app.teams(id),
    participant_id UUID REFERENCES app.users(id),
    type VARCHAR(40) NOT NULL CHECK (type IN ('clipboard_copy','clipboard_paste','ctrl_c','ctrl_v','ctrl_shift_i','repeated_suspicious_activity','admin_warning','other')),
    severity VARCHAR(20) NOT NULL DEFAULT 'low' CHECK (severity IN ('low','medium','high','critical')),
    status VARCHAR(20) NOT NULL DEFAULT 'new' CHECK (status IN ('new','under_review','confirmed','dismissed','action_taken')),
    warning_issued BOOLEAN NOT NULL DEFAULT false,
    penalty_applied BOOLEAN NOT NULL DEFAULT false,
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    detected_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    source VARCHAR(40) NOT NULL DEFAULT 'client',
    details JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_app_incidents_event_id ON app.incidents(event_id);
CREATE INDEX IF NOT EXISTS ix_app_incidents_team_id ON app.incidents(team_id);
CREATE INDEX IF NOT EXISTS ix_app_incidents_status ON app.incidents(status);
CREATE INDEX IF NOT EXISTS ix_app_incidents_severity ON app.incidents(severity);
CREATE INDEX IF NOT EXISTS ix_app_incidents_occurred_at ON app.incidents(occurred_at DESC);
CREATE INDEX IF NOT EXISTS ix_app_incidents_participant_type_time ON app.incidents(participant_id,type,detected_at DESC);

CREATE TABLE IF NOT EXISTS app.incident_events (
    id UUID PRIMARY KEY,
    incident_id UUID NOT NULL REFERENCES app.incidents(id) ON DELETE CASCADE,
    timestamp TIMESTAMPTZ NOT NULL DEFAULT now(),
    kind VARCHAR(40) NOT NULL,
    detail TEXT NOT NULL,
    actor_id UUID REFERENCES app.users(id)
);
CREATE INDEX IF NOT EXISTS ix_app_incident_events_incident_id ON app.incident_events(incident_id);
CREATE TABLE IF NOT EXISTS app.incident_notes (
    id UUID PRIMARY KEY,
    incident_id UUID NOT NULL REFERENCES app.incidents(id) ON DELETE CASCADE,
    timestamp TIMESTAMPTZ NOT NULL DEFAULT now(),
    admin_id UUID NOT NULL REFERENCES app.users(id),
    body TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_app_incident_notes_incident_id ON app.incident_notes(incident_id);
CREATE TABLE IF NOT EXISTS app.warnings (
    id UUID PRIMARY KEY,
    incident_id UUID REFERENCES app.incidents(id),
    event_id UUID NOT NULL REFERENCES app.events(id),
    team_id UUID NOT NULL REFERENCES app.teams(id),
    participant_id UUID REFERENCES app.users(id),
    admin_id UUID NOT NULL REFERENCES app.users(id),
    body TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_app_warnings_team_id ON app.warnings(team_id);
ALTER TABLE app.score_ledger_entries ADD COLUMN IF NOT EXISTS category VARCHAR(40);
ALTER TABLE app.score_ledger_entries ADD COLUMN IF NOT EXISTS incident_id UUID REFERENCES app.incidents(id);
CREATE INDEX IF NOT EXISTS ix_app_score_ledger_category ON app.score_ledger_entries(category);
CREATE INDEX IF NOT EXISTS ix_app_score_ledger_incident_id ON app.score_ledger_entries(incident_id);
GRANT ALL ON app.incidents, app.incident_events, app.incident_notes, app.warnings TO app_api, gt_admin, scheduler;
