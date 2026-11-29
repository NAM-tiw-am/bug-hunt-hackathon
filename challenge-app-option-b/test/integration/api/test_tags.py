"""Tag endpoint tests (Option A: test/integration/api/tags.test.js)."""

from __future__ import annotations

from test.helpers.http import register_user, start_app


def test_tags_create_list_attach_and_list_notes() -> None:
    """Tag creation is unique and attaching the same note twice is idempotent."""
    app = start_app()
    try:
        account = register_user(app)
        cookie = account["cookie"]
        created = app.call("POST", "/api/tags", cookie=cookie, body={"name": "midterm"})
        assert created.status == 201
        duplicate = app.call("POST", "/api/tags", cookie=cookie, body={"name": "midterm"})
        assert duplicate.status == 409

        tag_id = created.body["tag"]["id"]
        attach = app.call("POST", f"/api/tags/{tag_id}/notes", cookie=cookie, body={"note_id": 2})
        assert attach.status == 201
        reattach = app.call("POST", f"/api/tags/{tag_id}/notes", cookie=cookie, body={"note_id": 2})
        assert reattach.status == 200, "re-attaching is idempotent"

        listing = app.call("GET", "/api/tags")
        midterm = next(tag for tag in listing.body["tags"] if tag["name"] == "midterm")
        assert midterm["note_count"] == 1
        seeded = next(tag for tag in listing.body["tags"] if tag["name"] == "cheatsheet")
        assert seeded["note_count"] == 2
    finally:
        app.close()


def test_tag_notes_endpoint_returns_that_tags_notes() -> None:
    """The cheatsheet tag ships attached to notes 2 and 9."""
    app = start_app()
    try:
        response = app.call("GET", "/api/tags/3/notes")
        assert response.status == 200
        assert response.body["tag"]["name"] == "cheatsheet"
        assert sorted(note["id"] for note in response.body["notes"]) == [2, 9], (
            "the cheatsheet tag ships attached to notes 2 and 9"
        )
        missing = app.call("GET", "/api/tags/999/notes")
        assert missing.status == 404
    finally:
        app.close()


def test_tag_note_ids_are_parsed_strictly() -> None:
    """Non-canonical tag ids answer 400 field_invalid."""
    app = start_app()
    try:
        for tag_id in ["1e0", "2.0", "3abc"]:
            response = app.call("GET", f"/api/tags/{tag_id}/notes")
            assert response.status == 400, f"{tag_id} is not a canonical tag id"
            assert response.body["error"] == "field_invalid"
        valid = app.call("GET", "/api/tags/3/notes")
        assert valid.status == 200
        assert valid.body["tag"]["id"] == 3
    finally:
        app.close()


def test_attaching_an_unknown_note_answers_404_note_not_found() -> None:
    """Unknown and malformed note ids are distinguished on attach."""
    app = start_app()
    try:
        account = register_user(app)
        cookie = account["cookie"]
        response = app.call("POST", "/api/tags/3/notes", cookie=cookie, body={"note_id": 99999})
        assert response.status == 404
        assert response.body["error"] == "note_not_found"
        malformed = app.call("POST", "/api/tags/3/notes", cookie=cookie, body={"note_id": "2abc"})
        assert malformed.status == 400
        assert malformed.body["error"] == "field_invalid"
    finally:
        app.close()
