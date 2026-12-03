-- 0026_audit_action_prefix_index.sql: make the audit log's action-prefix
-- filter sargable (merge review F4, follow-up to the action_prefix param on
-- GET /v1/admin/audit).
--
-- The console's incident activity feed queries the audit log with an action
-- prefix ("incident.") on every poll, and the table grows by one
-- malpractice.event_received receipt per accepted telemetry POST (up to
-- 30/min/participant during a live event). The first implementation compared
-- left(action, char_length(:ap)) = :ap, which is an expression on the column
-- and cannot use any btree index; a bare LIKE with the default collation
-- cannot use the plain ix_audit_entries_action index either. The endpoint now
-- emits an escaped LIKE :ap ESCAPE '\' (metacharacters escaped in Python, so
-- the match stays literal), and this migration adds the text_pattern_ops
-- index that turns it into an index range scan.
--
-- Re-runnable: IF NOT EXISTS, matching the migrate.sh schema_migrations
-- ledger. The plain equality index (ix_audit_entries_action) is kept: exact
-- action filters still use it.

CREATE INDEX IF NOT EXISTS ix_audit_entries_action_prefix ON audit.entries (action text_pattern_ops);
