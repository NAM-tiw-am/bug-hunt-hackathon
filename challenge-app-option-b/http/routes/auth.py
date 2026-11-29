"""Account routes (Option A: http/routes/auth.js)."""

from __future__ import annotations

from http.middleware.require_auth import require_auth
from http.middleware.session import clear_session, issue_session
from http.middleware.validate import _js_string_falsy, _js_trim, http_error
from http.serializers import serialize_user
from typing import Any

from db.client import open_db
from db.queries import users as users_queries
from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import JSONResponse, Response
from services import auth as auth_service

router = APIRouter(prefix="/api/auth")


@router.post("/register")
@router.post("/register/")
def register(body: dict[str, Any] = Body(default_factory=dict)) -> Response:
    db = open_db()
    email = _js_trim(_js_string_falsy(body.get("email"))).lower()
    if users_queries.find_by_email(db, email):
        raise http_error(409, "email_taken", "That email is already registered.")
    user = auth_service.register(db, body)
    response = JSONResponse(status_code=201, content={"user": serialize_user(user)})
    issue_session(response, user["id"])
    return response


@router.post("/login")
@router.post("/login/")
def login(body: dict[str, Any] = Body(default_factory=dict)) -> Response:
    db = open_db()
    user = auth_service.login(db, body)
    response = JSONResponse(status_code=200, content={"user": serialize_user(user)})
    issue_session(response, user["id"])
    return response


@router.post("/logout")
@router.post("/logout/")
def logout(request: Request) -> Response:
    response = Response(status_code=204)
    clear_session(request, response)
    return response


@router.get("/me")
@router.get("/me/")
def me(request: Request, user: dict[str, Any] = Depends(require_auth)) -> dict[str, Any]:
    db = open_db()
    fresh = users_queries.find_by_id(db, user["id"])
    return {"user": serialize_user(fresh)}
