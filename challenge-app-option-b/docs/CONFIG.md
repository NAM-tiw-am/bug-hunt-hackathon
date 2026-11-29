# Marina configuration

Every duration in this codebase is in seconds, every size in rows or bytes.
There are no millisecond values in configuration; the one place that thinks
in milliseconds is the rate limiter window, documented below.

## Sources

1. `config/default.py` holds the static defaults, with units in comments.
2. `config/env.py` applies environment overrides and parsing rules.
3. Environment variables win; everything else falls back to the defaults.

## Values

| Key | Default | Env override | Unit | Used by |
| --- | --- | --- | --- | --- |
| `session_ttl_seconds` | 604800 (7 days) | - | seconds | session cookie Max-Age and session row expiry (`http/middleware/session.py`) |
| `json_body_limit_bytes` | 65536 | - | bytes | JSON body byte guard in `main.py` |
| `digest_interval_seconds` | 300 | `MARINA_DIGEST_S` | seconds | digest worker cadence (`workers/digest.py`) |
| `port` | not applied | `MARINA_PORT` (read but unused) | TCP port | legacy config-shape knob; the listener is fixed at `127.0.0.1:8081` |
| `host` | not applied | `MARINA_HOST` (read but unused) | address | legacy config-shape knob; the listener is fixed at `127.0.0.1:8081` |
| `database_file` | `data/marina.sqlite` | `MARINA_DB` | path | `db/client.py`; `:memory:` is supported |
| `page_limit` | 25 | `MARINA_PAGE_LIMIT` | rows | list endpoints via `domain/pagination.py` `clamp_limit` |

## Rate limiter

The credential endpoints (register, login) sit behind a fixed-window limiter
(`http/middleware/rate_limit.py`): `WINDOW_MS` is 60000 milliseconds (one
minute) and `MAX_REQUESTS_PER_WINDOW` is 40 attempts per client IP. The 41st
attempt inside one window receives a 429 with `Retry-After`. The clock is
`time.monotonic()` and the bucket key is `request.client.host`.

## Digest worker cadence

`MARINA_DIGEST_S` overrides `digest_interval_seconds` (default 300 seconds).
`start_worker` applies a 30-second floor, so a configured value below 30 still
runs the worker every 30 seconds. The worker is a daemon thread with a
stoppable `Event.wait` loop, started from the `main.py` lifespan.

## Page size rules

`MARINA_PAGE_LIMIT` must parse to a positive integer; anything else falls
back to 25. Explicit `?limit=` values are clamped to [1, 100] by
`clamp_limit`; page numbers start at 1 and never produce a negative offset.

## Proxy and listener

The included `nginx.conf` serves `public/` statically and proxies `/api` to
`http://127.0.0.1:8081`. `python main.py` starts uvicorn on that fixed
loopback target; the documented `uvicorn main:app --port 8081` command selects
the same port. `MARINA_PORT` and `MARINA_HOST` are kept only for config-shape
parity with Option A: no code path uses them to set the listener, so setting
them has no effect on where the app binds. For the nginx deployment the app
always listens on `127.0.0.1:8081`.
