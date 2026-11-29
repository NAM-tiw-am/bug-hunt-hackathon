"""Comment endpoint tests (Option A: test/integration/api/comments.test.js)."""

from __future__ import annotations

from test.helpers.http import register_user, start_app


def test_comments_post_list_chronologically_edit_and_delete() -> None:
    """Comments are ordered by time and editable only by their author."""
    app = start_app()
    try:
        first_user = register_user(app)
        second_user = register_user(app)
        created = app.call(
            "POST",
            "/api/notes",
            cookie=first_user["cookie"],
            body={"title": "Comment target", "body": "body", "subject": "databases"},
        )
        note_id = created.body["note"]["id"]
        first = app.call(
            "POST", "/api/comments", cookie=first_user["cookie"], body={"note_id": note_id, "body": "first"}
        )
        assert first.status == 201
        second = app.call(
            "POST", "/api/comments", cookie=second_user["cookie"], body={"note_id": note_id, "body": "second"}
        )
        assert second.status == 201
        listing = app.call("GET", f"/api/comments/{note_id}")
        assert len(listing.body["comments"]) == 2
        assert [comment["body"] for comment in listing.body["comments"]] == ["first", "second"], "chronological order"
        assert listing.body["comments"][0]["author_name"] == "Tester 1"

        edit = app.call(
            "PUT",
            f"/api/comments/{first.body['comment']['id']}",
            cookie=first_user["cookie"],
            body={"body": "first (edited)"},
        )
        assert edit.status == 200
        edit_other = app.call(
            "PUT",
            f"/api/comments/{first.body['comment']['id']}",
            cookie=second_user["cookie"],
            body={"body": "nope"},
        )
        assert edit_other.status == 404
        remove = app.call("DELETE", f"/api/comments/{second.body['comment']['id']}", cookie=second_user["cookie"])
        assert remove.status == 204
        after = app.call("GET", f"/api/comments/{note_id}")
        assert len(after.body["comments"]) == 1
    finally:
        app.close()


def test_invalid_note_ids_answer_400_without_driver_text() -> None:
    """A malformed note id never leaks SQLite or constraint text."""
    app = start_app()
    try:
        account = register_user(app)
        cookie = account["cookie"]
        response = app.call("POST", "/api/comments", cookie=cookie, body={"note_id": "abc", "body": "hi"})
        assert response.status == 400
        assert response.body["error"] == "note_id_invalid"
        flat = str(response.body).lower()
        assert "constraint" not in flat, "no driver error text in the response"
        assert "sqlite" not in flat, "no driver name in the response"
        missing = app.call("POST", "/api/comments", cookie=cookie, body={"note_id": 4242, "body": "hi"})
        assert missing.status == 404
    finally:
        app.close()
