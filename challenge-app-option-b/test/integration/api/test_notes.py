"""Note feed and ownership tests (Option A: test/integration/api/notes.test.js)."""

from __future__ import annotations

from datetime import datetime
from http.middleware.validate import MAX_SAFE_INTEGER

from db.queries import notes as notes_queries

from test.helpers.db import open_db
from test.helpers.http import register_user, start_app


def _iso_ms(value: str) -> float:
    """Parse a stored UTC timestamp to epoch milliseconds."""
    return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp() * 1000


def test_note_list_honors_the_default_page_size() -> None:
    """The seed ships twelve notes in newest-first order."""
    app = start_app()
    try:
        response = app.call("GET", "/api/notes")
        assert response.status == 200
        assert len(response.body["notes"]) == 12, "the campus seed ships twelve notes"
        assert response.body["notes"][0]["id"] == 12, "default order is newest first"
    finally:
        app.close()


def test_note_payloads_carry_the_author_block() -> None:
    """author_name is a plain string field, not a nested object."""
    app = start_app()
    try:
        response = app.call("GET", "/api/notes")
        note = response.body["notes"][0]
        assert isinstance(note["author_name"], str), "author_name must be a plain string field"
        assert note["author_name"] == "Mira Chen"
    finally:
        app.close()


def test_subject_filter_returns_only_that_subject() -> None:
    """A subject query narrows the feed to three networks notes."""
    app = start_app()
    try:
        response = app.call("GET", "/api/notes?subject=networks")
        assert response.status == 200
        assert len(response.body["notes"]) == 3
        for note in response.body["notes"]:
            assert note["subject"] == "networks"
    finally:
        app.close()


def test_sort_by_title_asc_starts_alphabetically() -> None:
    """Title sorting is alphabetical ascending by default and descending otherwise."""
    app = start_app()
    try:
        response = app.call("GET", "/api/notes?sort=title&order=asc")
        assert response.body["notes"][0]["title"] == "Container networking basics"
        response_two = app.call("GET", "/api/notes?sort=title")
        assert response_two.body["notes"][0]["title"] == "Why B-trees beat linear scans"
    finally:
        app.close()


def test_create_list_mine_edit_and_delete_round_trip() -> None:
    """A signed-in user can create, list, edit and remove their own note."""
    app = start_app()
    try:
        account = register_user(app)
        cookie = account["cookie"]
        created = app.call(
            "POST",
            "/api/notes",
            cookie=cookie,
            body={"title": "Hello world", "body": "first body", "subject": "networks"},
        )
        assert created.status == 201
        mine = app.call("GET", "/api/notes/mine", cookie=cookie)
        assert mine.status == 200
        assert len(mine.body["notes"]) == 1, "a created note appears in its author's list"
        assert mine.body["notes"][0]["author_id"] == created.body["note"]["author_id"]

        edited = app.call(
            "PUT",
            f"/api/notes/{created.body['note']['id']}",
            cookie=cookie,
            body={"title": "Hello edited", "body": "second body", "subject": "networks"},
        )
        assert edited.status == 200
        assert _iso_ms(edited.body["note"]["updated_at"]) > _iso_ms(edited.body["note"]["created_at"]), (
            "an edit stamps updated_at strictly after created_at"
        )

        others = app.call("DELETE", f"/api/notes/{created.body['note']['id']}")
        assert others.status == 401, "deleting needs a session"
        removed = app.call("DELETE", f"/api/notes/{created.body['note']['id']}", cookie=cookie)
        assert removed.status == 204
        gone = app.call("GET", f"/api/notes/{created.body['note']['id']}")
        assert gone.status == 404
    finally:
        app.close()


def test_an_edit_stamps_last_edited_after_creation() -> None:
    """The schema trigger, not application code, advances updated_at."""
    app = start_app()
    try:
        db = open_db()
        updated = notes_queries.update_note(
            db,
            1,
            2,
            "Why B-trees beat linear scans (rev)",
            "updated body",
            "databases",
        )
        assert updated, "the seeded author can edit note 1"
        response = app.call("GET", "/api/notes/1")
        assert response.body["note"]["updated_at"] is not None, "updated_at present after an edit"
        assert _iso_ms(response.body["note"]["updated_at"]) > _iso_ms(response.body["note"]["created_at"]), (
            "updated_at strictly after created_at"
        )
    finally:
        app.close()


def test_notes_cannot_be_edited_by_anyone_but_the_author() -> None:
    """A non-author's edit answers 404 and leaves the note untouched."""
    app = start_app()
    try:
        first = register_user(app)
        second = register_user(app)
        created = app.call(
            "POST",
            "/api/notes",
            cookie=first["cookie"],
            body={"title": "Mine", "body": "mine", "subject": "systems"},
        )
        note_id = created.body["note"]["id"]
        hijack = app.call(
            "PUT",
            f"/api/notes/{note_id}",
            cookie=second["cookie"],
            body={"title": "Hacked", "body": "nope", "subject": "systems"},
        )
        assert hijack.status == 404
        still = app.call("GET", f"/api/notes/{note_id}")
        assert still.body["note"]["title"] == "Mine"
    finally:
        app.close()


def test_page_two_returns_the_next_disjoint_slice() -> None:
    """Paging exposes consecutive, non-overlapping slices of the feed."""
    app = start_app()
    try:
        all_notes = app.call("GET", "/api/notes?limit=100")
        assert all_notes.status == 200
        ordered_ids = [note["id"] for note in all_notes.body["notes"]]
        assert len(ordered_ids) >= 4, "the seed has at least two full pages"

        first = app.call("GET", "/api/notes?limit=2&page=1")
        second = app.call("GET", "/api/notes?limit=2&page=2")
        assert first.status == 200
        assert second.status == 200
        first_ids = [note["id"] for note in first.body["notes"]]
        second_ids = [note["id"] for note in second.body["notes"]]
        assert len(first_ids) == 2
        assert len(second_ids) == 2
        assert first_ids == ordered_ids[:2], "page one follows the default order"
        assert second_ids == ordered_ids[2:4], "page two is the next slice of that order"
        assert len(set(first_ids + second_ids)) == 4, "the pages do not overlap"
        assert first.body["page"]["offset"] == 0
        assert second.body["page"]["offset"] == 2
    finally:
        app.close()


def test_an_oversized_page_number_returns_an_empty_page() -> None:
    """A huge page number clamps to a safe, bindable offset."""
    app = start_app()
    try:
        response = app.call("GET", "/api/notes?limit=2&page=100000000000000000000")
        assert response.status == 200
        assert response.body["notes"] == []
        offset = response.body["page"]["offset"]
        assert isinstance(offset, int) and 0 <= offset <= MAX_SAFE_INTEGER, "the offset stays bindable by SQLite"
    finally:
        app.close()


def test_note_ids_are_parsed_strictly() -> None:
    """Non-canonical ids answer 400 field_invalid, not 404 or 422."""
    app = start_app()
    try:
        for note_id in ["1.5", "7abc"]:
            response = app.call("GET", f"/api/notes/{note_id}")
            assert response.status == 400, f"{note_id} is not a canonical note id"
            assert response.body["error"] == "field_invalid"
    finally:
        app.close()


def test_title_sort_is_case_insensitive_with_an_id_tie_break() -> None:
    """NOCASE title sorting breaks equal titles by ascending id."""
    app = start_app()
    try:
        account = register_user(app)
        created = app.call(
            "POST",
            "/api/notes",
            cookie=account["cookie"],
            body={"title": "subnetting cheatsheet", "body": "lowercase copy", "subject": "networks"},
        )
        assert created.status == 201
        response = app.call("GET", "/api/notes?sort=title&order=asc&limit=100")
        titles = [note["title"].lower() for note in response.body["notes"]]
        for index in range(1, len(titles)):
            assert titles[index - 1] <= titles[index], "titles are ordered case-insensitively"
        tied = [note for note in response.body["notes"] if note["title"].lower() == "subnetting cheatsheet"]
        assert [note["id"] for note in tied] == [2, created.body["note"]["id"]], (
            "equal titles break ties by ascending id"
        )
    finally:
        app.close()


def test_a_non_owner_cannot_delete_someone_elses_note() -> None:
    """A non-author's delete answers 404 and leaves the note alive."""
    app = start_app()
    try:
        first = register_user(app)
        second = register_user(app)
        created = app.call(
            "POST",
            "/api/notes",
            cookie=first["cookie"],
            body={"title": "Private", "body": "body", "subject": "systems"},
        )
        assert created.status == 201
        note_id = created.body["note"]["id"]
        hijack = app.call("DELETE", f"/api/notes/{note_id}", cookie=second["cookie"])
        assert hijack.status == 404
        assert hijack.body["error"] == "note_not_found"
        still = app.call("GET", f"/api/notes/{note_id}")
        assert still.status == 200, "the note survives a non-owner delete"
    finally:
        app.close()
