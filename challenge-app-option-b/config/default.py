"""Static defaults for the Marina app.

Units are documented here and in docs/CONFIG.md: durations are seconds,
sizes are rows or bytes, nothing is milliseconds.
"""

# Session cookie lifetime in seconds (7 days). Signed in users stay signed in
# for this long; see http/middleware/session.py for the cookie.
session_ttl_seconds = 604800

# Maximum accepted JSON request body, in bytes.
json_body_limit_bytes = 65536

# Admin digest worker cadence, in seconds.
digest_interval_seconds = 300

# Default page size for list endpoints, in rows.
page_limit = 25

# Legacy config-shape values, unused: the nginx deployment binds uvicorn to
# the fixed target 127.0.0.1:8081 rather than reading these or their env vars.
port = 4173
host = "127.0.0.1"

# SQLite database file. MARINA_DB overrides this path; ":memory:" is supported.
database_file = "data/marina.sqlite"
