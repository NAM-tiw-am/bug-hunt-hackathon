"""Registration and login orchestration.

Emails are unique and lowercase, names are short, and passwords need at least
eight characters. Hashing is delegated to :mod:`domain.auth`, which salts every
account separately.
"""

from __future__ import annotations

from http.middleware.validate import (
    _js_length,
    _js_nullish_string,
    http_error,
    require_email,
    require_string,
)

from db.queries import users as users_queries
from domain import auth as auth_domain


def register(db, raw):
    """Validate a new account, insert it, purge stale sessions and return it."""
    data = raw or {}
    clean_email = require_email(data.get("email"))
    clean_name = require_string(data.get("name"), "name", min=1, max=80)
    clean_password = _js_nullish_string(data.get("password"))
    if _js_length(clean_password) < 8:
        raise http_error(400, "password_weak", "Passwords need at least 8 characters.")
    user = users_queries.create_user(
        db,
        email=clean_email,
        name=clean_name,
        password_hash=auth_domain.hash_password(clean_password),
        is_admin=False,
    )
    users_queries.delete_expired_sessions(db)
    return user


def login(db, raw):
    """Verify credentials without revealing whether the account exists."""
    data = raw or {}
    clean_email = require_email(data.get("email"))
    password = _js_nullish_string(data.get("password"))
    user = users_queries.find_by_email(db, clean_email)
    if not user or not auth_domain.verify_password(password, user["password_hash"]):
        raise http_error(401, "bad_credentials", "Email or password did not match.")
    users_queries.delete_expired_sessions(db)
    return user
