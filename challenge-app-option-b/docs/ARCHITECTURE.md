# Marina architecture

## Layering

nginx fronts the app: it serves `public/` statically and proxies `/api` to
the FastAPI listener. Behind it, requests flow in one direction; each layer
only talks to the one below it.

```text
nginx                  static public/ and /api reverse proxy
   |
public/ (browser)      ES modules, hash router, render helpers
   |
http/routes/           FastAPI APIRouters: parse, guard, delegate, serialize
   |
services/              use cases: validation, authorization, orchestration
   |
domain/                pure rules: hashing, sanitize, slugs, sort whitelist
   |
db/queries/            parameterized SQL only, one module per table
   |
db/client.py           sqlite3 connection + schema init (schema.sql + migrate.py)
```

Cross-cutting pieces live in `http/middleware/`: cookie sessions
(`session.py`), route guards (`require_auth.py`), input helpers
(`validate.py`), the fixed-window rate limiter for credential endpoints
(`rate_limit.py`), and the central error handler that keeps database driver
details out of responses (`error_handler.py`). Serializers in
`http/serializers/` own the public field names documented in `docs/API.md`.
`main.py` wires the request context, asset-version middleware, rate limiter,
sessions, routers, static files and the digest worker lifespan.

## Conventions

- Each route module builds one `APIRouter`, all wired in `main.py`. Request
  bodies are plain `dict` values and path ids are `str`, validated by hand so
  malformed input answers the shared 400 envelope instead of a framework 422.
- Query modules accept row-shaped `sqlite3.Row` objects (snake_case keys) and
  never construct SQL from request input; sort keys go through the whitelist
  in `domain/pagination.py`.
- Services raise `ApiError` objects with `status` and `code`; the central
  handler turns them into JSON. Unknown errors become a generic 500.
- The digest worker runs from the `main.py` lifespan on a daemon thread with a
  stoppable wait loop and is also importable as `run_once(db)` so it can be
  driven step by step.
- The browser app is a no-build ES-module SPA. Modules never touch the DOM
  at import time; wiring happens in `app.js` and in exported `wire*`
  helpers, which keeps the client modules importable from tests. The files
  under `public/` are identical to the other application variant.

## Test layout

`test/unit/domain/` covers the pure rules. `test/integration/api/` boots the
real app with an in-memory database through FastAPI's `TestClient` and
exercises the HTTP contract, including a cold-start and warm-start smoke pass.
