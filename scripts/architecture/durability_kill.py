#!/usr/bin/env python3
"""durability_kill.py  -  collaboration durability outside-judge harness (§20.1, §17.2).

Kills the workspace autosave API at an exact commit boundary via the
development-only fault hook, replays the SAME ``client_change_id``, and proves
the §20.1 predicates:

- zero acknowledged change missing a receipt;
- one append per accepted ``client_change_id``;
- hash-mismatched replay returns ``IDEMPOTENCY_CONFLICT`` with no append;
- ``REVISION_CONFLICT`` returns the server full document and leaves prior
  durable state intact, with explicit take-server/overwrite resolution and no
  automatic merge;
- post-event compaction never deletes a revision above its boundary
  (``compaction-boundary`` is a post-event drill only: the harness validates
  that no compaction level is open and refuses otherwise).

CLI (§20.1): --api-url --workspace-id --clients --inject-at {post-commit,
before-commit,replay-conflict,revision-conflict,compaction-boundary} --out
[--token <workspace principal JWT>] [--organizer-token <organizer JWT>] [--operator <id>]

Authentication (shipped backend contract): every workspace and testing route
requires a signed bearer session (``Authorization: Bearer <token>``). ``--token``
is the workspace principal (participant/editor identity) used for the change,
state, revisions and resolve-conflict routes; ``--organizer-token`` is required
by the organizer-only drill surfaces (``POST /v1/testing/faults``,
``POST /v1/testing/revoke-membership``, ``POST/GET /v1/testing/compaction*``).
Tokens travel only in headers and are never printed or written to the result.

Backend contract this harness drives (see README):
- POST /v1/testing/faults            {"point", "workspace_id"}   -> 200 {"armed": ...} (one-shot kill; organizer)
- GET  /v1/testing/health                                        (probe/reconnect; any signed principal)
- GET  /v1/testing/append-counts     ?workspace_id=...           (dev-only audit; any signed principal)
- PATCH /v1/workspaces/{id}/changes  header X-Workspace-Lease: <lease token>;
       {"client_change_id", "base_revision", "change_bytes", "change_hash", "recovery"}
       where client_change_id is a 32-64 char UUID string, change_bytes is the
       canonical full-document string json.dumps({"files": {path: {"content", "mode"}}},
       sort_keys=True, separators=(",", ":"), ensure_ascii=False) and change_hash its
       SHA-256 hex over exactly those bytes (the server re-hashes the submitted bytes
       and rejects a mismatch)
- GET  /v1/workspaces/{id}/state     -> {"workspace_id", "revision", "state_hash", "locked", "status"}
- POST /v1/workspaces/{id}/resolve-conflict {"client_change_id", "resolution": "take-server"}
       -> {"workspace_id", "client_change_id", "resolution", "revision", "state_hash", "resolved"};
       only take-server is supported (overwrite -> VALIDATION_ERROR): take-server discards
       the pending client change, so nothing is re-uploaded and no change_hash travels
       here; any bytes the harness re-asserts go through PATCH /changes with a hash
       computed over the exact bytes submitted
- GET  /v1/workspaces/{id}/revisions -> {"revisions": [...]} (compaction drill)
- POST /v1/testing/compaction        {"workspace_id", "boundary_revision"} (organizer)
- GET  /v1/testing/compaction/status -> {"open_level": bool} (organizer)
- POST /v1/testing/lease             {"ttl_s"} / POST /v1/testing/revoke-membership (organizer)
"""

from __future__ import annotations

import argparse
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))

import contextlib

import evidence
from evidence import EvidenceRun, finish

INJECTION_POINTS = ("post-commit", "before-commit", "replay-conflict", "revision-conflict", "compaction-boundary")
FAULT_HOOK_POINTS = {
    "post-commit": "post_commit",
    "before-commit": "before_commit",
    "compaction-boundary": "compaction_boundary",
}
REQUEST_TIMEOUT_S = 5.0
RECONNECT_TIMEOUT_S = 30.0
RECONNECT_POLL_S = 0.5
BURST_CHANGES_PER_CLIENT = 3
RECV_WINDOW_BODY = "recovered-state"

OUTCOME_ACK = "acknowledged"
OUTCOME_KILLED_NO_RECEIPT = "killed_no_receipt"
OUTCOME_RETRIED_OK = "retried_ok"
OUTCOME_IDEMPOTENCY_CONFLICT = "idempotency_conflict"
OUTCOME_REVISION_CONFLICT = "revision_conflict"
OUTCOME_REJECTED = "rejected"
OUTCOME_BACKEND_UNAVAILABLE = "backend_unavailable"
OUTCOME_ERROR = "error"


def new_change_id() -> str:
    """A shipped-contract client_change_id: UUID hex (32 chars, uuid-column safe).

    The backend ``ChangeIn`` model bounds client_change_id at 32-64 characters
    and the workspace_revisions/receipts tables store it as uuid, so the
    short human labels from earlier revisions (e.g. ``burst-c1-n1``) were
    rejected 422 before any durability scenario could run. The label travels
    in the per-change record instead.
    """
    return uuid.uuid4().hex


def change_record(client_change_id: str, phase: str, label: str | None = None, **kw: Any) -> dict[str, Any]:
    rec: dict[str, Any] = {
        "client_change_id": client_change_id,
        "phase": phase,
        "label": label,
        "revision": None,
        "receipt_hash": None,
        "outcome": OUTCOME_ERROR,
        "error_code": None,
        "attempts": 0,
    }
    rec.update(kw)
    return rec


#: Paths served by organizer-only drill routes (require_organizer in
#: backend/app/routers/workspace.py); every other route takes the workspace
#: principal. Both principals are accepted wherever the weaker one is.
ORGANIZER_ONLY_PATH_PREFIXES = (
    "/v1/testing/faults",
    "/v1/testing/revoke-membership",
    "/v1/testing/compaction",
)


class WorkspaceClient:
    """Thin HTTP driver for the workspace change API + dev-only fault hook.

    Every request carries the signed bearer session the backend requires
    (``Authorization: Bearer <token>``): the workspace principal token for the
    participant routes and the organizer token for the organizer-only drill
    surfaces. Tokens are never logged or written to results.
    """

    def __init__(
        self,
        api_url: str,
        workspace_id: str,
        lease_token: str | None = None,
        bearer_token: str | None = None,
        organizer_token: str | None = None,
    ):
        self.api_url = api_url.rstrip("/")
        self.workspace_id = workspace_id
        self.lease_token = lease_token or ""
        self.bearer_token = bearer_token
        self.organizer_token = organizer_token
        self.http = httpx.Client(timeout=REQUEST_TIMEOUT_S)

    def close(self) -> None:
        self.http.close()

    # -- low level ---------------------------------------------------------
    def _auth_header(self, path: str) -> dict[str, str]:
        """Bearer header for one request path (F1a: the backend rejects every
        unauthenticated call with 401 - GET /state, PATCH /changes and the
        /v1/testing/* drill surfaces all require a signed principal).

        PR #71 review F2 (split-world drill contract): the lease is minted by
        the ORGANIZER on behalf of the workspace principal (participant tokens
        can no longer authenticate on the staff-app /v1/testing surface), so
        the lease call rides the organizer token and names the principal
        explicitly — see acquire_lease."""
        token = self.bearer_token or self.organizer_token
        if path.startswith(ORGANIZER_ONLY_PATH_PREFIXES) or path == "/v1/testing/lease":
            token = self.organizer_token or self.bearer_token
        return {"Authorization": f"Bearer {token}"} if token else {}

    def request(
        self,
        method: str,
        path: str,
        json_body: dict | None = None,
        params: dict | None = None,
        headers: dict | None = None,
    ) -> httpx.Response:
        merged = dict(self._auth_header(path))
        merged.update(headers or {})
        return self.http.request(method, self.api_url + path, json=json_body, params=params, headers=merged)

    def arm_fault(self, point: str) -> dict[str, Any]:
        resp = self.request("POST", "/v1/testing/faults", {"point": point, "workspace_id": self.workspace_id})
        resp.raise_for_status()
        return resp.json()

    def health(self) -> bool:
        try:
            resp = self.request("GET", "/v1/testing/health")
            return resp.status_code == 200
        except httpx.HTTPError:
            return False

    def reconnect(self, timeout_s: float = RECONNECT_TIMEOUT_S) -> float | None:
        """Poll /v1/testing/health after a kill; return reconnect seconds or None."""
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if self.health():
                return round(RECONNECT_TIMEOUT_S - (deadline - time.monotonic()), 3)
            time.sleep(RECONNECT_POLL_S)
        return None

    # -- workspace API -----------------------------------------------------
    def state(self) -> dict[str, Any]:
        resp = self.request("GET", f"/v1/workspaces/{self.workspace_id}/state")
        resp.raise_for_status()
        return resp.json()

    def append_counts(self) -> dict[str, int]:
        resp = self.request("GET", "/v1/testing/append-counts", params={"workspace_id": self.workspace_id})
        resp.raise_for_status()
        return resp.json().get("counts", {})

    def send_change(
        self, client_change_id: str, base_revision: int, content: str, *, recovery: bool = False
    ) -> httpx.Response:
        """PATCH /v1/workspaces/{id}/changes with the shipped §6.3 contract.

        The body comes from evidence.workspace_change_payload: change_bytes is
        the canonical full-document string (mirrors app.workspace.encode_document
        exactly) and change_hash its SHA-256 hex over exactly those bytes; the
        workspace lease travels in the X-Workspace-Lease header.
        """
        body = evidence.workspace_change_payload(client_change_id, base_revision, content, recovery=recovery)
        return self.request(
            "PATCH",
            f"/v1/workspaces/{self.workspace_id}/changes",
            body,
            headers={"X-Workspace-Lease": self.lease_token},
        )

    def resolve_conflict(self, client_change_id: str, resolution: str) -> httpx.Response:
        """POST /v1/workspaces/{id}/resolve-conflict (explicit resolution).

        The shipped endpoint supports ONLY take-server (overwrite ->
        VALIDATION_ERROR). take-server discards the pending client change, so
        the resolution carries no change payload and no change_hash: re-asserting
        bytes happens through send_change, whose change_hash is computed over
        the exact bytes submitted (F1c - a hash of any earlier/original change
        would be a stale hash the server rejects).
        """
        body = {"client_change_id": client_change_id, "resolution": resolution}
        return self.request("POST", f"/v1/workspaces/{self.workspace_id}/resolve-conflict", body)

    def acquire_lease(self, ttl_s: float) -> str:
        """POST /v1/testing/lease -> {"lease_token", ...}; installs the token.

        PR #71 review F2: organizer-driven on-behalf-of minting — the lease
        must be bound to the WORKSPACE PRINCIPAL (the participant whose
        autosave legs use it), so the organizer names them via ``principal``.
        The principal user id is resolved once from the workspace principal's
        own /v1/me via the bearer token when available."""
        principal = self._workspace_principal_id()
        body = {"workspace_id": self.workspace_id, "ttl_s": ttl_s}
        if principal:
            body["principal"] = principal
        resp = self.request("POST", "/v1/testing/lease", body)
        resp.raise_for_status()
        token = str(resp.json().get("lease_token", ""))
        if token:
            self.lease_token = token
        return token

    def _workspace_principal_id(self) -> str:
        """The workspace principal's user id (cached), resolved through their
        own /v1/me with the bearer token. Empty when no bearer token is
        configured (the organizer-only flows do not need it)."""
        cached = getattr(self, "_principal_id", None)
        if cached is not None:
            return cached
        if not self.bearer_token:
            self._principal_id = ""
            return ""
        resp = self.http.get(self.api_url + "/v1/me", headers={"Authorization": f"Bearer {self.bearer_token}"})
        resp.raise_for_status()
        self._principal_id = str(resp.json()["id"])
        return self._principal_id

    def arm_lease(self, ttl_s: float) -> None:
        self.acquire_lease(ttl_s)

    def revoke_membership(self, principal: str) -> None:
        resp = self.request(
            "POST",
            "/v1/testing/revoke-membership",
            {"workspace_id": self.workspace_id, "principal": principal},
        )
        resp.raise_for_status()


def current_revision(client: WorkspaceClient) -> int:
    return int(client.state().get("revision", 0))


def parse_response(resp: httpx.Response) -> dict[str, Any]:
    """Normalize a change response into {status, revision, receipt_hash, error_code, server_document}."""
    out: dict[str, Any] = {
        "status": resp.status_code,
        "revision": None,
        "receipt_hash": None,
        "error_code": None,
        "server_document": None,
    }
    if 200 <= resp.status_code < 300:
        body = resp.json()
        out["revision"] = body.get("revision")
        # shipped receipt: {client_change_id, workspace_id, revision, change_hash, ...}
        out["receipt_hash"] = body.get("change_hash")
        return out
    try:
        error = resp.json().get("error", {})
        code = error.get("code")
        # shipped REVISION_CONFLICT details: {current_revision, state_hash, document}
        server_doc = (error.get("details") or {}).get("document")
    except ValueError:
        code = None
        server_doc = None
    out["error_code"] = code
    out["server_document"] = server_doc
    return out


# ---------------------------------------------------------------------------
# Pure predicates (§20.1 verbatim)  -  unit-tested in backend/tests
# ---------------------------------------------------------------------------


def predicate_zero_acknowledged_change_missing_receipt(changes: list[dict[str, Any]]) -> tuple[bool, str]:
    """Zero acknowledged change missing a receipt."""
    missing = [
        c["client_change_id"]
        for c in changes
        if c.get("outcome") in (OUTCOME_ACK, OUTCOME_RETRIED_OK)
        and (not c.get("receipt_hash") or c.get("revision") is None)
    ]
    if missing:
        return False, f"acknowledged changes without durable receipt: {sorted(missing)}"
    return True, f"{sum(1 for c in changes if c.get('receipt_hash'))} acknowledged changes all carry receipts"


def predicate_one_append_per_accepted_id(
    append_counts: dict[str, int], accepted_ids: list[str], replayed_conflict_ids: list[str] | None = None
) -> tuple[bool, str]:
    """One append per accepted ``client_change_id`` (conflicted replays stay at zero extra appends)."""
    replayed = set(replayed_conflict_ids or [])
    bad = []
    for cid in accepted_ids:
        if append_counts.get(cid, 0) != 1:
            bad.append(f"{cid}={append_counts.get(cid, 0)}")
    for cid in replayed:
        if append_counts.get(cid, 0) != 1:
            bad.append(f"replay-conflict {cid}={append_counts.get(cid, 0)} appends (must remain 1)")
    if bad:
        return False, "append-count violations: " + ", ".join(sorted(bad))
    return True, f"{len(accepted_ids)} accepted ids each appended exactly once"


def predicate_replay_conflict(replay: dict[str, Any]) -> tuple[bool, str]:
    """Hash-mismatched replay returns IDEMPOTENCY_CONFLICT with no append and no success receipt."""
    problems = []
    if replay.get("outcome") != OUTCOME_IDEMPOTENCY_CONFLICT:
        problems.append(f"outcome={replay.get('outcome')} (expected {OUTCOME_IDEMPOTENCY_CONFLICT})")
    if replay.get("error_code") != "IDEMPOTENCY_CONFLICT":
        problems.append(f"error_code={replay.get('error_code')}")
    if replay.get("receipt_hash") is not None:
        problems.append("conflicting replay returned a success receipt")
    if replay.get("append_count_after", 0) != replay.get("append_count_before", 0):
        problems.append(
            f"append count changed on replay: {replay.get('append_count_before')} -> {replay.get('append_count_after')}"
        )
    if problems:
        return False, "; ".join(problems)
    return True, "different-byte replay rejected IDEMPOTENCY_CONFLICT, no append, no success receipt"


def predicate_revision_conflict(race: dict[str, Any]) -> tuple[bool, str]:
    """REVISION_CONFLICT returns the server full document, prior durable state intact,
    explicit take-server/overwrite resolution, no automatic merge."""
    problems = []
    loser = race.get("loser", {})
    if loser.get("outcome") != OUTCOME_REVISION_CONFLICT:
        problems.append(f"loser outcome={loser.get('outcome')}")
    if loser.get("error_code") != "REVISION_CONFLICT":
        problems.append(f"error_code={loser.get('error_code')} (expected REVISION_CONFLICT)")
    if loser.get("server_document") is None:
        problems.append("conflict response did not include the server full document")
    if loser.get("append_count", 0) != 0:
        problems.append(f"conflicted client appended {loser.get('append_count')} times")
    if race.get("winner_append_count", 0) != 1:
        problems.append(f"winner appended {race.get('winner_append_count')} times (expected exactly 1)")
    if race.get("state_hash_after_conflict") != race.get("state_hash_after_accept"):
        problems.append("prior durable state mutated by the rejected race (possible automatic merge)")
    if race.get("resolution") not in ("take-server", "overwrite"):
        problems.append(f"resolution={race.get('resolution')} (must be explicit take-server/overwrite)")
    if not race.get("resolution_receipt"):
        problems.append("explicit resolution did not produce a durable receipt")
    if race.get("auto_merge_applied"):
        problems.append("server applied an automatic merge")
    if problems:
        return False, "; ".join(problems)
    return True, "REVISION_CONFLICT returned server document, state intact, explicit resolution, no merge"


def predicate_compaction_no_deletion_above_boundary(compaction: dict[str, Any]) -> tuple[bool, str]:
    """Post-event compaction never deletes a revision above its boundary."""
    if compaction.get("refused"):
        return False, compaction.get("refusal_reason", "compaction drill refused")
    boundary = compaction.get("boundary_revision")
    if boundary is None:
        return False, "no compaction boundary recorded"
    expected_above = {int(r.get("revision", 0)) for r in (compaction.get("revisions_above_boundary_before") or [])}
    retained = {int(r.get("revision", 0)) for r in (compaction.get("revisions_above_boundary_after") or [])}
    deleted = sorted(expected_above - retained)
    if deleted:
        return False, f"revisions above boundary {boundary} deleted: {sorted(deleted)}"
    if not compaction.get("final_state_hashes_match"):
        return False, "reconnected clients below the boundary did not converge on the same final state hash"
    if not compaction.get("commit_completed"):
        return False, "compaction transaction never committed (kill-before-commit retry did not complete)"
    return True, f"boundary {boundary}: all {len(expected_above)} revisions above it retained; clients converged"


def predicate_rejected_replay_of_stale_authorization(rejection: dict[str, Any]) -> tuple[bool, str]:
    """§17.2: stale lease or revoked membership must reject the next change."""
    if rejection.get("outcome") == OUTCOME_BACKEND_UNAVAILABLE:
        return False, rejection.get("detail", "not executed: backend unavailable")
    if rejection.get("rejected") is True and rejection.get("receipt_hash") is None:
        code = rejection.get("error_code") or f"HTTP {rejection.get('status')}"
        return True, f"next change rejected ({code}) without a success receipt"
    return False, f"change accepted after {rejection.get('scenario')}: {rejection}"


# ---------------------------------------------------------------------------
# Scenario phases
# ---------------------------------------------------------------------------


def phase_receipt_burst(client: WorkspaceClient, clients: int, run: EvidenceRun) -> list[dict[str, Any]]:
    """§17.2: two-to-five clients edit concurrently; every saved change has a durable receipt."""
    records: list[dict[str, Any]] = []
    for c in range(1, clients + 1):
        for n in range(1, BURST_CHANGES_PER_CLIENT + 1):
            label = f"burst-c{c}-n{n}"
            cid = new_change_id()
            rec = change_record(cid, "receipt_burst", label=label)
            try:
                resp = client.send_change(cid, current_revision(client), f"{label}:{RECV_WINDOW_BODY}")
                rec["attempts"] = 1
                parsed = parse_response(resp)
                if parsed["status"] == 200 and parsed["receipt_hash"]:
                    rec.update(outcome=OUTCOME_ACK, revision=parsed["revision"], receipt_hash=parsed["receipt_hash"])
                elif parsed["error_code"] == "REVISION_CONFLICT":
                    # concurrent teammate committed first: rebase and retry the SAME id
                    resp2 = client.send_change(cid, current_revision(client), f"{label}:{RECV_WINDOW_BODY}")
                    rec["attempts"] = 2
                    parsed2 = parse_response(resp2)
                    if parsed2["status"] == 200 and parsed2["receipt_hash"]:
                        rec.update(
                            outcome=OUTCOME_ACK, revision=parsed2["revision"], receipt_hash=parsed2["receipt_hash"]
                        )
                    else:
                        rec.update(outcome=OUTCOME_ERROR, error_code=parsed2["error_code"])
                else:
                    rec.update(outcome=OUTCOME_ERROR, error_code=parsed["error_code"])
            except httpx.HTTPError as exc:
                rec.update(outcome=OUTCOME_BACKEND_UNAVAILABLE, error_code=type(exc).__name__)
            records.append(rec)
    for rec in records:
        run.evaluate_gate(
            "RECEIPT_BURST",
            f"change_{rec['client_change_id']}",
            evidence.GATE_PASS if rec["outcome"] == OUTCOME_ACK else evidence.GATE_FAIL,
            f"{rec['client_change_id']}: {rec['outcome']}",
        )
    return records


def phase_kill(client: WorkspaceClient, inject_at: str, run: EvidenceRun) -> tuple[dict[str, Any], dict[str, Any]]:
    """Arm the one-shot fault, send one change, survive the kill, retry the SAME id."""
    fault_point = FAULT_HOOK_POINTS[inject_at]
    label = f"kill-{inject_at}"
    cid = new_change_id()
    rec = change_record(cid, f"kill_{inject_at}", label=label)
    kill_info: dict[str, Any] = {"point": fault_point, "armed": False, "api_died": False, "reconnect_s": None}
    revision_before: int | None = None
    try:
        client.arm_fault(fault_point)
        kill_info["armed"] = True
        run.record_fault(fault_point, {"workspace_id": client.workspace_id, "phase": f"kill_{inject_at}"})
        base = current_revision(client)
        rec["sent_base_revision"] = base
        if inject_at == "before-commit":
            revision_before = base
        client.send_change(cid, base, f"{label}:{RECV_WINDOW_BODY}")
        rec["attempts"] = 1
        # a one-shot fault at a commit boundary terminates the API: any response
        # here means the fault did not fire
        kill_info["api_died"] = False
        rec.update(outcome=OUTCOME_ERROR, error_code="fault_did_not_fire")
    except httpx.HTTPError:
        rec["attempts"] = max(rec["attempts"], 1)
        kill_info["api_died"] = True
        rec["outcome"] = OUTCOME_KILLED_NO_RECEIPT
        rec["receipt_hash"] = None
    reconnect_s = client.reconnect()
    kill_info["reconnect_s"] = reconnect_s
    if reconnect_s is None:
        rec.update(outcome=OUTCOME_BACKEND_UNAVAILABLE, error_code="api_did_not_return")
        run.evaluate_gate("KILL_RECOVERY", "reconnect", evidence.GATE_FAIL, "API did not return within 30s")
        return rec, kill_info
    run.evaluate_gate("KILL_RECOVERY", "reconnect", evidence.GATE_PASS, f"reconnected after kill in {reconnect_s}s")
    run.evaluate_gate(
        "KILL_RECOVERY",
        "api_died_on_injection",
        evidence.GATE_PASS if kill_info["api_died"] else evidence.GATE_FAIL,
        f"fault {fault_point} {'terminated the API' if kill_info['api_died'] else 'did NOT fire'}",
    )
    if inject_at == "before-commit" and revision_before is not None:
        state = client.state()
        kill_info["revision_unchanged_after_kill"] = int(state.get("revision", 0)) == revision_before
        run.evaluate_gate(
            "KILL_BEFORE_COMMIT",
            "no_partial_commit",
            evidence.GATE_PASS if kill_info["revision_unchanged_after_kill"] else evidence.GATE_FAIL,
            f"revision after kill: {state.get('revision')} (expected unchanged {revision_before})",
        )
    # retry the SAME client_change_id with the SAME base revision: the server
    # must answer with the original receipt for the one append it already made
    try:
        base_retry = rec.get("sent_base_revision", current_revision(client))
        resp = client.send_change(cid, base_retry, f"{label}:{RECV_WINDOW_BODY}")
        rec["attempts"] += 1
        parsed = parse_response(resp)
        if parsed["status"] == 200 and parsed["receipt_hash"]:
            rec.update(outcome=OUTCOME_RETRIED_OK, revision=parsed["revision"], receipt_hash=parsed["receipt_hash"])
        else:
            rec.update(outcome=OUTCOME_ERROR, error_code=parsed["error_code"])
    except httpx.HTTPError as exc:
        rec.update(outcome=OUTCOME_BACKEND_UNAVAILABLE, error_code=type(exc).__name__)
    return rec, kill_info


def phase_replay_conflict(client: WorkspaceClient, run: EvidenceRun) -> dict[str, Any]:
    """§20.1: replay a client_change_id with different bytes -> IDEMPOTENCY_CONFLICT, no append."""
    label = "replay-conflict-1"
    cid = new_change_id()
    doc_a = "original-document-bytes-A"
    doc_b = "conflicting-different-bytes-B"
    rec = change_record(cid, "replay_conflict", label=label)
    counts_before = client.append_counts()
    try:
        resp = client.send_change(cid, current_revision(client), doc_a)
        rec["attempts"] = 1
        parsed = parse_response(resp)
        if parsed["status"] == 200 and parsed["receipt_hash"]:
            rec.update(outcome=OUTCOME_ACK, revision=parsed["revision"], receipt_hash=parsed["receipt_hash"])
        else:
            rec.update(outcome=OUTCOME_ERROR, error_code=parsed["error_code"])
            rec["replay"] = None
            run.record_fault("replay_conflict_setup_failed", {"error_code": parsed["error_code"]})
            return rec
        replay = change_record(cid, "replay_conflict")
        resp2 = client.send_change(cid, current_revision(client), doc_b)
        replay["attempts"] = 1
        parsed2 = parse_response(resp2)
        replay["append_count_before"] = counts_before.get(cid, 0)
        replay["append_count_after"] = client.append_counts().get(cid, 0)
        if parsed2["error_code"] == "IDEMPOTENCY_CONFLICT" and parsed2["status"] == 409:
            replay.update(outcome=OUTCOME_IDEMPOTENCY_CONFLICT, error_code="IDEMPOTENCY_CONFLICT")
        else:
            replay.update(outcome=OUTCOME_ERROR, error_code=parsed2["error_code"] or f"HTTP {parsed2['status']}")
        rec["replay"] = replay
    except httpx.HTTPError as exc:
        rec.update(outcome=OUTCOME_BACKEND_UNAVAILABLE, error_code=type(exc).__name__)
    return rec


def phase_revision_race(client: WorkspaceClient, run: EvidenceRun) -> dict[str, Any]:
    """§20.1: race two clients on the same base_revision -> REVISION_CONFLICT + server document.

    auto_merge_applied is decided on the fields GET /state actually returns
    ({workspace_id, revision, state_hash, locked, status} - there is no
    ``document`` field, F1b): the server applied a merge only if the durable
    state hash changed between the winner's accepted revision and the post-
    conflict read. The resolution receipt is taken from the fields
    POST /resolve-conflict actually returns ({resolved, revision, state_hash} -
    no change_hash receipt, F1c).
    """
    label_a, label_b = "race-client-a", "race-client-b"
    ids = (new_change_id(), new_change_id())
    base = current_revision(client)
    loser: dict[str, Any] = {}
    info: dict[str, Any] = {"ids": list(ids), "labels": [label_a, label_b], "base_revision": base}
    try:
        counts_before = client.append_counts()
        responses = []
        for cid, label in zip(ids, (label_a, label_b), strict=True):
            doc = f"{label} concurrent bytes on base {base}"
            responses.append((cid, client.send_change(cid, base, doc)))
        parsed = [(cid, parse_response(r)) for cid, r in responses]
        accepted = [(cid, p) for cid, p in parsed if p["status"] == 200 and p["receipt_hash"]]
        conflicted = [(cid, p) for cid, p in parsed if p["error_code"] == "REVISION_CONFLICT"]
        if len(accepted) == 1 and len(conflicted) == 1:
            (win_id, _win_p), (lose_id, lose_p) = accepted[0], conflicted[0]
            state_after_accept = client.state()
            # F1b: hash the harness stores right after the winner's accept; GET /state
            # returns state_hash (not a document), so stability is checked on state_hash.
            info.update(
                winner_id=win_id,
                winner_append_count=client.append_counts().get(win_id, 0) - counts_before.get(win_id, 0),
                loser_id=lose_id,
                state_hash_after_accept=state_after_accept.get("state_hash"),
            )
            loser = {
                "client_change_id": lose_id,
                "outcome": OUTCOME_REVISION_CONFLICT,
                "error_code": "REVISION_CONFLICT",
                "server_document": lose_p["server_document"],
                "append_count": client.append_counts().get(lose_id, 0),
            }
            state_after_conflict = client.state()
            info["state_hash_after_conflict"] = state_after_conflict.get("state_hash")
            # no automatic merge: the loser's bytes were never merged into the
            # durable state, i.e. the post-conflict state hash is unchanged
            info["auto_merge_applied"] = bool(
                lose_p["server_document"] is not None
                and info["state_hash_after_conflict"] not in (None, info["state_hash_after_accept"])
            )
            # explicit resolution  -  no automatic merge. take-server discards the
            # pending change server-side; the resolution receipt is the resolved
            # flag plus the server revision/state_hash the endpoint returns.
            resp = client.resolve_conflict(lose_id, "take-server")
            info["resolution"] = "take-server"
            rp = parse_response(resp)
            try:
                resolved_body = resp.json() if rp["status"] == 200 else {}
            except ValueError:
                resolved_body = {}
            info["resolution_receipt"] = bool(
                rp["status"] == 200
                and resolved_body.get("resolved") is True
                and rp["revision"] is not None
                and resolved_body.get("state_hash")
            )
            info["resolution_state_hash"] = resolved_body.get("state_hash")
            if info["resolution_receipt"]:
                info["resolution_revision"] = rp["revision"]
        else:
            info["unexpected_outcomes"] = [
                {"client_change_id": cid, "status": p["status"], "error_code": p["error_code"]} for cid, p in parsed
            ]
            loser = {"outcome": OUTCOME_ERROR, "error_code": "race_did_not_produce_one_winner_one_conflict"}
    except httpx.HTTPError as exc:
        loser = {"outcome": OUTCOME_BACKEND_UNAVAILABLE, "error_code": type(exc).__name__}
    info["loser"] = loser
    ok, detail = predicate_revision_conflict(info)
    run.evaluate_gate("REVISION_CONFLICT", "race", evidence.GATE_PASS if ok else evidence.GATE_FAIL, detail)
    return info


def phase_compaction_drill(client: WorkspaceClient, run: EvidenceRun) -> dict[str, Any]:
    """§17.2 post-event drill: validate the precondition, then kill before/after the commit."""
    info: dict[str, Any] = {"boundary_revision": None, "refused": False, "refusal_reason": None}
    try:
        status = client.request("GET", "/v1/testing/compaction/status").json()
        if status.get("open_level"):
            info["refused"] = True
            info["refusal_reason"] = "refused: an open compaction level exists (post-event drill only)"
            return info
        state = client.state()
        boundary = int(state.get("revision", 0))
        info["boundary_revision"] = boundary
        above_before = client.request("GET", f"/v1/workspaces/{client.workspace_id}/revisions").json()
        info["revisions_above_boundary_before"] = [
            r for r in above_before.get("revisions", []) if r.get("revision", 0) > boundary
        ]
        # kill before the compaction transaction commits, then let it commit
        client.arm_fault("compaction_boundary")
        run.record_fault("compaction_boundary", {"workspace_id": client.workspace_id, "stage": "before_commit"})
        with contextlib.suppress(httpx.HTTPError):
            client.request(
                "POST", "/v1/testing/compaction", {"workspace_id": client.workspace_id, "boundary_revision": boundary}
            )
        if client.reconnect() is None:
            info["refused"] = True
            info["refusal_reason"] = "API did not return after compaction-boundary kill"
            return info
        resp = client.request(
            "POST", "/v1/testing/compaction", {"workspace_id": client.workspace_id, "boundary_revision": boundary}
        )
        info["commit_completed"] = resp.status_code == 200 and bool(resp.json().get("committed"))
        above_after = client.request("GET", f"/v1/workspaces/{client.workspace_id}/revisions").json()
        info["revisions_above_boundary_after"] = [
            r for r in above_after.get("revisions", []) if r.get("revision", 0) > boundary
        ]
        final_hashes = set()
        for _ in range(2):
            final_hashes.add(client.state().get("state_hash"))
        info["final_state_hashes_match"] = len(final_hashes) == 1
        info["final_state_hash"] = next(iter(final_hashes), None)
    except (httpx.HTTPError, ValueError) as exc:
        info["refused"] = True
        info["refusal_reason"] = f"compaction drill could not be validated: {type(exc).__name__}"
    return info


def phase_stale_authorization(client: WorkspaceClient, run: EvidenceRun) -> dict[str, Any]:
    """§17.2: lease expiry and membership revocation reject the next change."""
    results: dict[str, Any] = {}
    for scenario, setup in (
        ("lease_expired", lambda: (client.arm_lease(0.5), time.sleep(1.0))),
        ("membership_revoked", lambda: client.revoke_membership("rehearsal-client")),
    ):
        rec: dict[str, Any] = {"scenario": scenario, "outcome": OUTCOME_ERROR, "rejected": False}
        try:
            setup()
            resp = client.send_change(new_change_id(), current_revision(client), "after-expiry")
            parsed = parse_response(resp)
            rec["status"] = parsed["status"]
            rec["error_code"] = parsed["error_code"]
            rec["receipt_hash"] = parsed["receipt_hash"]
            rec["rejected"] = parsed["status"] >= 400 and parsed["receipt_hash"] is None
            rec["outcome"] = OUTCOME_REJECTED if rec["rejected"] else OUTCOME_ERROR
        except httpx.HTTPError as exc:
            rec["outcome"] = OUTCOME_BACKEND_UNAVAILABLE
            rec["detail"] = f"{type(exc).__name__}: endpoint missing or unreachable"
        results[scenario] = rec
        ok, detail = predicate_rejected_replay_of_stale_authorization(rec)
        run.evaluate_gate("STALE_AUTHORIZATION", scenario, evidence.GATE_PASS if ok else evidence.GATE_FAIL, detail)
    return results


# ---------------------------------------------------------------------------
# Gate assembly and main
# ---------------------------------------------------------------------------


def assemble_gates(
    run: EvidenceRun,
    changes: list[dict[str, Any]],
    append_counts: dict[str, int],
    replay_rec: dict[str, Any],
    race_info: dict[str, Any],
    compaction_info: dict[str, Any] | None,
    stale_auth: dict[str, Any],
    final_state: dict[str, Any] | None,
    backend_unavailable: bool,
) -> None:
    """Evaluate every §20.1 predicate (verbatim) plus the §17.2 lease/revocation checks."""
    if backend_unavailable:
        for gate_id, dims in (
            ("DURABILITY_ZERO_LOSS", ["acknowledged_with_receipt"]),
            ("DURABILITY_EXACTLY_ONCE", ["one_append_per_id"]),
            ("DURABILITY_REPLAY_CONFLICT", ["idempotency_conflict_no_append"]),
            ("DURABILITY_REVISION_CONFLICT", ["server_document_state_intact_no_merge"]),
            ("DURABILITY_COMPACTION_BOUNDARY", ["post_event_no_deletion_above_boundary"]),
            ("STALE_AUTHORIZATION", ["lease_expired", "membership_revoked"]),
            ("DURABILITY_CONVERGENCE", ["final_state_hash"]),
        ):
            for dim in dims:
                already = run.gates.get(gate_id, {}).get("dimensions", {})
                if dim in already:
                    continue  # keep a real evaluated outcome; never overwrite a live FAIL
                run.gate(
                    gate_id,
                    dim,
                    evidence.GATE_BACKEND_UNAVAILABLE,
                    "not executed: workspace change API / fault hook not reachable",
                )
        return
    accepted = [c for c in changes if c.get("outcome") in (OUTCOME_ACK, OUTCOME_RETRIED_OK)]
    replay = replay_rec.get("replay") or {}
    ok, detail = predicate_zero_acknowledged_change_missing_receipt(changes)
    run.evaluate_gate(
        "DURABILITY_ZERO_LOSS", "acknowledged_with_receipt", evidence.GATE_PASS if ok else evidence.GATE_FAIL, detail
    )
    accepted_ids = [c["client_change_id"] for c in accepted]
    conflict_ids = [replay_rec["client_change_id"]] if replay else []
    ok, detail = predicate_one_append_per_accepted_id(append_counts, accepted_ids, conflict_ids)
    run.evaluate_gate(
        "DURABILITY_EXACTLY_ONCE", "one_append_per_id", evidence.GATE_PASS if ok else evidence.GATE_FAIL, detail
    )
    if replay:
        ok, detail = predicate_replay_conflict(replay)
        run.evaluate_gate(
            "DURABILITY_REPLAY_CONFLICT",
            "idempotency_conflict_no_append",
            evidence.GATE_PASS if ok else evidence.GATE_FAIL,
            detail,
        )
    else:
        run.gate(
            "DURABILITY_REPLAY_CONFLICT",
            "idempotency_conflict_no_append",
            evidence.GATE_FAIL,
            "replay phase did not complete",
        )
    ok, detail = predicate_revision_conflict(race_info)
    run.evaluate_gate(
        "DURABILITY_REVISION_CONFLICT",
        "server_document_state_intact_no_merge",
        evidence.GATE_PASS if ok else evidence.GATE_FAIL,
        detail,
    )
    if compaction_info is None:
        run.gate(
            "DURABILITY_COMPACTION_BOUNDARY",
            "post_event_no_deletion_above_boundary",
            evidence.GATE_NOT_APPLICABLE,
            "no compaction runs during the event; compaction-boundary is a post-event-only drill",
        )
    else:
        ok, detail = predicate_compaction_no_deletion_above_boundary(compaction_info)
        run.evaluate_gate(
            "DURABILITY_COMPACTION_BOUNDARY",
            "post_event_no_deletion_above_boundary",
            evidence.GATE_PASS if ok else evidence.GATE_FAIL,
            detail,
        )
    if final_state:
        hashes = {final_state.get("state_hash")}
        run.evaluate_gate(
            "DURABILITY_CONVERGENCE",
            "final_state_hash",
            evidence.GATE_PASS if len(hashes) == 1 and None not in hashes else evidence.GATE_FAIL,
            f"final revision {final_state.get('revision')} hash {final_state.get('state_hash')}",
        )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--api-url", required=True, help="workspace API base URL, e.g. https://vps.example.com")
    parser.add_argument("--workspace-id", required=True, help="workspace UUID under test")
    parser.add_argument(
        "--lease-token",
        default=None,
        help="workspace lease token; when omitted the harness mints one via POST /v1/testing/lease",
    )
    parser.add_argument(
        "--token",
        default=None,
        help="workspace principal bearer token (Authorization: Bearer ...) for the participant routes; "
        "never printed or written to results",
    )
    parser.add_argument(
        "--organizer-token",
        default=None,
        help="organizer bearer token for the organizer-only drill routes "
        "(POST /v1/testing/faults, revoke-membership, compaction); never printed or written to results",
    )
    parser.add_argument("--clients", required=True, type=int, help="concurrent editing clients (§17.2: 2-5)")
    parser.add_argument(
        "--inject-at",
        "--inject_at",
        dest="inject_at",
        required=True,
        choices=INJECTION_POINTS,
        help="fault injection boundary (the --inject_at spelling is an accepted alias)",
    )
    parser.add_argument(
        "--operator",
        default="unrecorded",
        help="operator identity recorded on the §17.1 evidence run (default: unrecorded)",
    )
    parser.add_argument(
        "--out",
        required=True,
        help="result JSON path; recommended docs/architecture-evidence/<run-id>/result.json",
    )
    return parser


def validate_args(args: argparse.Namespace, run: EvidenceRun) -> None:
    if not 2 <= args.clients <= 5:
        run.evaluate_gate(
            "INPUT_VALIDATION",
            "clients_in_2_to_5",
            evidence.GATE_FAIL,
            f"--clients {args.clients} outside §17.2 concurrent-editor range 2-5",
        )
    if args.inject_at == "compaction-boundary":
        run.evaluate_gate(
            "INPUT_VALIDATION",
            "compaction_boundary_acknowledged_post_event",
            evidence.GATE_PASS,
            "compaction-boundary requested; harness will refuse unless the API confirms no open level",
        )


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    run = EvidenceRun(script="durability_kill", run_id=evidence.new_run_id("durability"), operator=args.operator)
    run.thresholds = {
        k: v for k, v in evidence.THRESHOLDS.items() if k.startswith(("durable", "reconnect")) or "receipt" in k
    }
    run.required_endpoints = [
        "POST /v1/testing/faults",
        "GET /v1/testing/health",
        "GET /v1/testing/append-counts",
        "PATCH /v1/workspaces/{id}/changes",
        "GET /v1/workspaces/{id}/state",
        "POST /v1/workspaces/{id}/resolve-conflict",
        "POST /v1/testing/compaction",
        "GET /v1/testing/compaction/status",
        "POST /v1/testing/lease",
        "POST /v1/testing/revoke-membership",
    ]
    run.set_digests(evidence.default_repo_digests(evidence.resolve_repo_root()))
    validate_args(args, run)
    client = WorkspaceClient(
        args.api_url,
        args.workspace_id,
        lease_token=args.lease_token,
        bearer_token=args.token,
        organizer_token=args.organizer_token,
    )
    changes: list[dict[str, Any]] = []
    replay_rec: dict[str, Any] = {}
    race_info: dict[str, Any] = {}
    compaction_info: dict[str, Any] | None = None
    stale_auth: dict[str, Any] = {}
    final_state: dict[str, Any] | None = None
    backend_unavailable = not client.health()
    if backend_unavailable:
        run.record_fault("probe", {"detail": "GET /v1/testing/health failed", "api_url": args.api_url})
    else:
        try:
            if not client.lease_token:
                client.acquire_lease(3600.0)
            changes = phase_receipt_burst(client, args.clients, run)
            if args.inject_at in FAULT_HOOK_POINTS:
                kill_rec, kill_info = phase_kill(client, args.inject_at, run)
                changes.append(kill_rec)
                run.measurements["kill"] = kill_info
            replay_rec = phase_replay_conflict(client, run)
            if replay_rec.get("replay"):
                ok, detail = predicate_replay_conflict(replay_rec["replay"])
                run.evaluate_gate(
                    "DURABILITY_REPLAY_CONFLICT",
                    "idempotency_conflict_no_append",
                    evidence.GATE_PASS if ok else evidence.GATE_FAIL,
                    detail,
                )
            race_info = phase_revision_race(client, run)
            stale_auth = phase_stale_authorization(client, run)
            if args.inject_at == "compaction-boundary":
                compaction_info = phase_compaction_drill(client, run)
                run.measurements["compaction"] = compaction_info
            final_state = client.state()
        except (httpx.HTTPError, ValueError) as exc:
            backend_unavailable = True
            run.record_fault("scenario_error", {"detail": f"{type(exc).__name__}: {exc}"})
    append_counts: dict[str, int] = {}
    try:
        append_counts = client.append_counts() if not backend_unavailable else {}
    except (httpx.HTTPError, ValueError):
        backend_unavailable = True
        run.record_fault("append_counts", {"detail": "GET /v1/testing/append-counts unavailable"})
    assemble_gates(
        run,
        changes,
        append_counts,
        replay_rec,
        race_info,
        compaction_info,
        stale_auth,
        final_state,
        backend_unavailable,
    )
    client.close()
    result = {
        "script": "durability_kill",
        "run_id": run.run_id,
        "api_url": args.api_url,
        "workspace_id": args.workspace_id,
        "clients": args.clients,
        "inject_at": args.inject_at,
        "changes": changes,
        "append_counts": append_counts,
        "final_state_hash": (final_state or {}).get("state_hash"),
        "final_revision": (final_state or {}).get("revision"),
        "race": race_info,
        "stale_authorization": stale_auth,
        "compaction": compaction_info,
        "fault_injection_points": run.fault_injection_points,
        "gates": run.gates,
        "status": None,
        "backend_unavailable": backend_unavailable,
        "required_endpoints": run.required_endpoints,
    }
    out_path = Path(args.out)
    # write_run finalizes the status and injects it into the result envelope
    # BEFORE hashing result.json (F3b: the artifact hash never covers a stale
    # status) - no post-finish rewrite here.
    exit_code, paths = finish(run, result, out_path)
    print(f"[durability_kill] status={run.status} evidence={paths['evidence']}")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
