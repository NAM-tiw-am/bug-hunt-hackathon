"""Cold and warm start smoke test (Option A: test/integration/api/smoke.test.js)."""

from __future__ import annotations

from test.helpers.http import cookie_max_age, register_user, start_app


def test_cold_and_warm_starts_answer_identically() -> None:
    """Health is stable except uptime, and both starts see twelve notes."""
    app = start_app()
    try:
        cold_health = app.call("GET", "/api/health")
        assert cold_health.status == 200
        assert cold_health.body["db"] == "ok"

        asset = app.client.get("/app.js")
        assert asset.status_code == 200
        assert len(asset.content) > 0, "static assets must be delivered in full"

        cold_notes = app.call("GET", "/api/notes")
        assert cold_notes.status == 200
        assert len(cold_notes.body["notes"]) == 12

        account = register_user(app)
        cookie, email, user = account["cookie"], account["email"], account["user"]
        mine = app.call("GET", "/api/notes/mine", cookie=cookie)
        assert mine.status == 200
        assert len(mine.body["notes"]) == 0
        assert user["id"] > 3, "seeded users come first"

        # Warm start: the same app process, data already on disk in memory.
        # uptime_s has one-second granularity, so compare every other field
        # exactly and allow uptime_s to cross at most one boundary.
        warm_health = app.call("GET", "/api/health")
        assert warm_health.status == 200
        cold_uptime = cold_health.body["uptime_s"]
        warm_uptime = warm_health.body["uptime_s"]
        cold_stable = {key: value for key, value in cold_health.body.items() if key != "uptime_s"}
        warm_stable = {key: value for key, value in warm_health.body.items() if key != "uptime_s"}
        assert warm_stable == cold_stable, "all stable health fields match across a warm start"
        assert (
            isinstance(cold_uptime, int) and isinstance(warm_uptime, int) and cold_uptime >= 0 and warm_uptime >= 0
        ), "uptime_s is a non-negative integer"
        assert abs(warm_uptime - cold_uptime) <= 1, "uptime_s crosses at most one second boundary"
        warm_notes = app.call("GET", "/api/notes")
        assert len(warm_notes.body["notes"]) == 12
        warm_login = app.call("POST", "/api/auth/login", body={"email": email, "password": "correct-horse-1"})
        assert warm_login.status == 200
        assert cookie_max_age(warm_login.setCookie) >= 604800
    finally:
        app.close()
