"""Error envelope and error catalog (spec §15).

Every API error uses the same shape:
    {"error": {"code", "message", "request_id", "details"}}
and carries an X-Request-Id response header. User-facing messages are stable,
generic where they must not leak account state (AUTH-1).
"""

from __future__ import annotations

import contextlib

from fastapi import Request
from fastapi.responses import JSONResponse

CATALOG: dict[str, tuple[int, str]] = {
    "AUTH_INVALID_CREDENTIALS": (401, "Email or password is incorrect."),
    "AUTH_TOKEN_EXPIRED": (401, "Your session expired. Please sign in again."),
    "AUTH_SESSION_REVOKED": (401, "Your session ended. Please sign in again."),
    "AUTH_RATE_LIMITED": (429, "Too many attempts. Try again in {n} seconds."),
    "AUTH_FORBIDDEN": (403, "You do not have access to this."),
    # PR-71 review finding 4 (P2): the shared login route refuses a VALID
    # credential on the portal that does not serve its role. 403 + a dedicated
    # code (not a 401) because the caller just proved password ownership: the
    # response is a portal handoff the frontend renders as a notice with the
    # target portal URL (details.portal / details.portal_url), never a generic
    # failure. Raise sites specialize the message per direction.
    "AUTH_WRONG_PORTAL": (403, "This account signs in on a different portal."),
    "RULES_NOT_ACCEPTED": (403, "Please accept the current rules to continue."),
    "ROUND_NOT_ACTIVE": (409, "This round is not active."),
    "ROUND_PAUSED": (409, "The round is paused. Your timer is stopped."),
    "ROUND_ENDED": (409, "Time is up. This report was not accepted."),
    "PAYLOAD_TOO_LARGE": (413, "The request body is too large."),
    "SUBMISSION_INVALID": (422, "Some fields are invalid."),
    "SUBMISSION_CAP_REACHED": (429, "You have reached the report limit for this file."),
    "SUBMISSION_COOLDOWN": (429, "Please wait {n} seconds before another report on this file."),
    "IDEMPOTENCY_CONFLICT": (409, "This request conflicts with an earlier one."),
    "DRAFT_VERSION_CONFLICT": (412, "This draft was changed in another tab."),
    "RUN_RATE_LIMITED": (429, "Please wait {n} seconds before running again."),
    "RUN_LANGUAGE_UNSUPPORTED": (422, "This language is not available."),
    "RUNNER_UNAVAILABLE": (503, "Running code is unavailable right now. You can still write and submit reports."),
    "FILE_NOT_FOUND": (404, "File not found."),
    "PATH_INVALID": (400, "Invalid path."),
    "KEY_NOT_AVAILABLE": (425, "The round has not started."),
    "SERVICE_DEGRADED": (503, "Service is busy. Your work is saved and will be sent automatically."),
    "ADMIN_STEP_UP_REQUIRED": (403, "Confirm your identity to continue."),
    "GROUND_TRUTH_LOCKED": (409, "This version is frozen. Create a revision."),
    "REPO_ALREADY_LOCKED": (409, "Your team already locked a repository option. The choice is final."),
    "REPO_NOT_LOCKED": (409, "Your team lead has not locked a repository yet."),
    "TEAM_FULL": (409, "This team is already at the member limit."),
    "LEVEL_NOT_OPEN": (409, "This level is not open yet."),
    "TEAM_GATE_BLOCKED": (409, "Your team cannot enter this level yet. Some teammates are still working."),
    "LEVEL_ALREADY_SUBMITTED": (409, "This level is already submitted and cannot be reopened."),
    "ARTIFACT_INVALID": (422, "The uploaded artifact is invalid."),
    "ARTIFACT_REQUIRED": (422, "This level needs an uploaded artifact or a computed diff."),
    # REM-045: per-team artifact quota (server-owned).
    "ARTIFACT_QUOTA_EXCEEDED": (
        429,
        "Your team has reached its artifact storage limit. Delete an unused artifact or wait for the level window to close.",
    ),
    "LOCATION_INVALID": (422, "One of the file locations is invalid."),
    "FLAG_INVALID": (422, "This flag was not accepted."),
    "FLAG_ALREADY_SUBMITTED": (409, "Your team already submitted this flag."),
    "NOT_FOUND": (404, "Not found."),
    "VALIDATION_ERROR": (422, "Some fields are invalid."),
    # ADM-GAP-06D: a published side-quest revision is frozen; corrections are
    # new revisions (migration 0030 immutability contract).
    "SIDEQUEST_REVISION_FROZEN": (409, "This revision is published and frozen. Create a new revision."),
    "INTERNAL_ERROR": (500, "Something went wrong. Reference: {request_id}."),
    # --- REM-006 finalization readiness gates ---
    "FINALIZE_BLOCKED": (409, "Event cannot be finalized: {reason}."),
    "RELEASE_BLOCKED": (409, "Results cannot be released: {reason}."),
    # --- REM-005 reason / two-person controls ---
    "REASON_REQUIRED": (422, "A reason is required for this action."),
    # --- REM-075 minimum client version gate ---
    "CLIENT_VERSION_UNSUPPORTED": (426, "Your app version is no longer supported. Please refresh."),
    # --- REM-007 answer pack / rescore protocol ---
    "RESCORE_NOT_AVAILABLE": (409, "Rescore is not available for this submission."),
    # --- REM-017 audit chain ---
    "AUDIT_CHAIN_BROKEN": (409, "Audit chain verification failed."),
    # --- REM-043 hidden functional tests ---
    "HIDDEN_TESTS_UNAVAILABLE": (501, "Hidden functional tests are not available: the runner is not configured."),
    # --- REM-036 runtime feature flags (operator kill switches) ---
    "FEATURE_FLAG_INVALID": (422, "Unknown or locked feature flag."),
    "SUBMISSIONS_DISABLED": (503, "Submissions are temporarily disabled by the operators."),
    "DISPUTES_DISABLED": (503, "Disputes are temporarily disabled by the operators."),
    # --- v3.6 workspace service (spec 6/7) ---
    "REVISION_CONFLICT": (409, "Your base revision is out of date. Choose take-server or overwrite."),
    "WORKSPACE_LEASE_EXPIRED": (401, "Your workspace lease expired. Reauthorize to continue."),
    "WORKSPACE_NOT_OPEN": (409, "This workspace is closed; the level was fenced."),
    "WORKSPACE_QUOTA_EXCEEDED": (429, "Workspace limit reached. Your work is saved locally; retry shortly."),
    "WORKSPACE_BACKPRESSURE": (429, "Server is busy. Your work is saved locally; retry shortly."),
    "WORKSPACE_NOT_READY": (409, "This level is not open yet; its base artifact is not frozen."),
    "WORKSPACE_BASE_MISMATCH": (409, "The level base manifest does not match; the level cannot open."),
    "WORKSPACE_STATE_CORRUPT": (500, "The workspace history failed verification. Reference: {request_id}."),
    "NOT_DUE": (409, "The deadline has not passed; auto-submit did not run."),
    "COMPACT_BLOCKED": (409, "Compaction is not allowed right now."),
    # --- v3.6 execution control plane (spec 10-13) ---
    "EXECUTION_DISABLED": (503, "Remote execution is unavailable right now. Your work is saved."),
    "EXECUTION_QUEUE_FULL": (429, "The execution queue is full. Please try again shortly."),
    "EXECUTION_ALREADY_QUEUED": (429, "You already have a command queued or running."),
    "EXECUTION_UNAVAILABLE": (503, "Execution capacity is unavailable; your command stays queued."),
    "TOOLCHAIN_UNAVAILABLE": (503, "This toolchain is not available right now."),
    "COMMAND_NOT_ALLOWED": (422, "This command is not in the approved list for this challenge."),
    "SESSION_NOT_ADMITTED": (409, "No active command context for this level. Admit one first."),
    "SESSION_LIMIT_REACHED": (429, "Your team already has an admitted command context."),
    "LEASE_MISMATCH": (409, "This execution lease is not valid for the current attempt."),
    "RESULT_STALE": (409, "This result arrived after its lease expired; it is retained as audit evidence."),
    "ARTIFACT_VERIFICATION_FAILED": (409, "Artifact verification failed before execution."),
    "PROVIDER_NOT_APPROVED": (422, "This advisory provider is not in the approved registry."),
    "ADVISORY_DISABLED": (503, "Advisory judging is disabled."),
}


def error_response(code: str, request_id: str, details: dict | None = None, message: str | None = None) -> JSONResponse:
    status, default = CATALOG.get(code, (400, "Request failed."))
    rendered = message or default
    with contextlib.suppress(KeyError, IndexError):
        rendered = rendered.format(request_id=request_id, **(details or {}))
    body = {"error": {"code": code, "message": rendered, "request_id": request_id, "details": details or {}}}
    return JSONResponse(status_code=status, content=body, headers={"X-Request-Id": request_id})


def require_reason(value: str | None, *, field: str = "reason") -> str:
    """REM-005 shared reason guard for lifecycle mutations.

    Single source for admin._require_reason and the review release route
    (PDF-NIT-7): a blank/whitespace reason is ``REASON_REQUIRED``; a reason
    outside 3..500 characters after strip is ``REASON_REQUIRED`` with a
    bounded-length detail. Returns the stripped reason.
    """
    if value is None or not value.strip():
        raise ApiError("REASON_REQUIRED")
    value = value.strip()
    if len(value) < 3 or len(value) > 500:
        raise ApiError("REASON_REQUIRED", details={field: "Reason must be 3..500 characters."})
    return value


class ApiError(Exception):
    def __init__(self, code: str, details: dict | None = None, message: str | None = None):
        status, default = CATALOG.get(code, (400, "Request failed."))
        self.code = code
        self.status = status
        self.message = message or default
        self.details = details or {}
        super().__init__(self.message)


async def api_error_handler(_: Request, exc: ApiError) -> JSONResponse:
    request_id = getattr(_.state, "request_id", "-")
    message = exc.message
    with contextlib.suppress(KeyError, IndexError):
        message = message.format(request_id=request_id, **exc.details)
    body = {"error": {"code": exc.code, "message": message, "request_id": request_id, "details": exc.details}}
    headers = {"X-Request-Id": request_id}
    # Surface a Retry-After header for the rate-limit / cooldown error codes so
    # clients (and our own frontend) can honour it (REM-022).  Only codes that
    # carry a real remaining-seconds value emit the header: a per-round cap is
    # not retryable after an invented five seconds, so a fabricated default
    # would misrepresent the condition and drive pointless retries. The v3.6
    # workspace quota/backpressure codes join them (spec 6.6: global byte
    # exhaustion returns retryable backpressure with Retry-After).
    if exc.code in (
        "AUTH_RATE_LIMITED",
        "SUBMISSION_COOLDOWN",
        "WORKSPACE_QUOTA_EXCEEDED",
        "WORKSPACE_BACKPRESSURE",
        "EXECUTION_QUEUE_FULL",  # finding 29: queue backpressure is retryable too
    ):
        retry_after = exc.details.get("retry_after_s")
        with contextlib.suppress(TypeError, ValueError):
            headers["Retry-After"] = str(int(retry_after))
    return JSONResponse(status_code=exc.status, content=body, headers=headers)


async def unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    request_id = getattr(request.state, "request_id", "-")
    message = CATALOG["INTERNAL_ERROR"][1].format(request_id=request_id)
    body = {"error": {"code": "INTERNAL_ERROR", "message": message, "request_id": request_id, "details": {}}}
    return JSONResponse(status_code=500, content=body, headers={"X-Request-Id": request_id})
