"""Audit route tests (Option A: test/integration/api/audit.test.js)."""

from __future__ import annotations

from test.helpers.http import start_app


def test_audit_pages_return_bounded_slices_and_reject_invalid_bounds() -> None:
    """Pages route honors bounds validation and returns seeded fragments."""
    app = start_app()
    try:
        default_res = app.call("GET", "/api/audit/pages")
        assert default_res.status == 200
        assert default_res.body["first"] == 1
        assert default_res.body["last"] == 3
        assert default_res.body["total"] == 3
        assert default_res.body["promise"] == "The upper bound is inclusive."
        assert [row["seq"] for row in default_res.body["rows"]] == [1, 2]

        upper = app.call("GET", "/api/audit/pages?first=3&last=4")
        assert upper.status == 200
        assert [row["seq"] for row in upper.body["rows"]] == [3]

        reversed_bounds = app.call("GET", "/api/audit/pages?first=3&last=1")
        assert reversed_bounds.status == 400
        assert reversed_bounds.body["error"] == "field_invalid"

        non_int = app.call("GET", "/api/audit/pages?first=abc")
        assert non_int.status == 400
        assert non_int.body["error"] == "field_invalid"
    finally:
        app.close()


def test_audit_schedule_classifies_rows_against_timestamp_boundary() -> None:
    """Schedule route compares timestamps deterministically and rejects invalid dates."""
    app = start_app()
    try:
        default_res = app.call("GET", "/api/audit/schedule")
        assert default_res.status == 200
        assert default_res.body["now"] == "2026-12-06T09:00:00.000Z"
        assert default_res.body["promise"] == "Campus deadlines are 23:59 IST."
        assert [(row["id"], row["status"]) for row in default_res.body["rows"]] == [
            ("library", "overdue"),
            ("lab", "on_time"),
        ]

        early = app.call("GET", "/api/audit/schedule?now=2026-12-05T23:00:00.000Z")
        assert early.status == 200
        assert [(row["id"], row["status"]) for row in early.body["rows"]] == [
            ("library", "on_time"),
            ("lab", "on_time"),
        ]

        date_only = app.call("GET", "/api/audit/schedule?now=2026-12-06")
        assert date_only.status == 200
        assert date_only.body["rows"][0]["status"] == "on_time"

        invalid = app.call("GET", "/api/audit/schedule?now=not-a-timestamp")
        assert invalid.status == 400
        assert invalid.body["error"] == "field_invalid"
    finally:
        app.close()


def test_audit_digest_tracks_cursor_deduplication_and_reset() -> None:
    """Digest route emits events, tracks cursor state, and resets cleanly."""
    app = start_app()
    try:
        reset1 = app.call("POST", "/api/audit/digest/reset")
        assert reset1.status == 200
        assert reset1.body["reset"] is True
        assert reset1.body["cursor"] == 0
        assert reset1.body["outbox_count"] == 0

        unknown = app.call("POST", "/api/audit/digest/run", body={"event_id": "EV-99", "title": "Unknown"})
        assert unknown.status == 200
        assert unknown.body["emitted"] is False
        assert unknown.body["reason"] == "unknown_event"

        first = app.call("POST", "/api/audit/digest/run", body={"event_id": "EV-1", "title": "Library hours"})
        assert first.status == 200
        assert first.body["emitted"] is True
        assert first.body["reason"] == "emitted"
        assert first.body["cursor"] == 1

        dup = app.call("POST", "/api/audit/digest/run", body={"event_id": "EV-1", "title": "Library hours"})
        assert dup.status == 200
        assert dup.body["emitted"] is False
        assert dup.body["reason"] == "duplicate"

        retry_at_cursor = app.call(
            "POST", "/api/audit/digest/run", body={"event_id": "EV-1", "title": "Library hours retry"}
        )
        assert retry_at_cursor.status == 200
        assert retry_at_cursor.body["emitted"] is True
        assert retry_at_cursor.body["cursor"] == 2

        second = app.call(
            "POST", "/api/audit/digest/run", body={"event_id": "EV-2", "title": "Campus wifi maintenance"}
        )
        assert second.status == 200
        assert second.body["emitted"] is True
        assert second.body["cursor"] == 3

        behind = app.call("POST", "/api/audit/digest/run", body={"event_id": "EV-1", "title": "Library hours stale"})
        assert behind.status == 200
        assert behind.body["emitted"] is False
        assert behind.body["reason"] == "behind_cursor"

        bad_input = app.call("POST", "/api/audit/digest/run", body={"event_id": "X", "title": "Y"})
        assert bad_input.status == 400
        assert bad_input.body["error"] == "field_invalid"

        reset2 = app.call("POST", "/api/audit/digest/reset")
        assert reset2.status == 200
        assert reset2.body["outbox_count"] == 0
    finally:
        app.close()
