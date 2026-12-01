"""WSS revision notifications (v3.6 spec §6.2/§6.3/§6.6).

A small authenticated notification channel publishing ONLY
``{workspace_id, revision, state_hash}`` frames after a durable commit. Frames
are generated under the per-workspace mutex inside the change transaction and
handed to this module post-commit; notification is never the sole copy of
content (clients fetch the full document over HTTPS).

- One notification socket per participant per workspace (§6.6): a second
  connect for the same user replaces the previous socket.
- Exact public-origin allowlist (no wildcard), same list as the CORS policy.
- Membership revocation and the submission fence close affected sockets under
  the caller's control (close_workspace_sockets) after their commit.
- A frame legitimately generated before revocation may already be in a client
  buffer; the architecture makes no claim to recall in-flight bytes (§6.2).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading

from fastapi import WebSocket

from .config import cors_origins, settings

logger = logging.getLogger("bughunt.workspace.sockets")


class _SocketEntry:
    __slots__ = ("loop", "user_id", "websocket")

    def __init__(self, user_id: str, websocket: WebSocket, loop: asyncio.AbstractEventLoop):
        self.user_id = user_id
        self.websocket = websocket
        self.loop = loop


# workspace_id -> list of live sockets (one per participant, §6.6)
_registry: dict[str, list[_SocketEntry]] = {}
_registry_lock = threading.Lock()

_SEND_TIMEOUT_S = 2.0


def allowed_origin(origin: str | None) -> bool:
    """Exact public-origin allowlist; absent Origin headers (same-origin WSS
    from the SPA) are accepted, every foreign origin is refused."""
    if origin is None or origin == "":
        return True
    return origin in cors_origins()


def register(workspace_id: str, user_id: str, websocket: WebSocket) -> None:
    """Register a socket, enforcing one socket per participant per workspace."""
    loop = asyncio.get_running_loop()
    entry = _SocketEntry(user_id, websocket, loop)
    with _registry_lock:
        sockets = _registry.setdefault(str(workspace_id), [])
        for existing in list(sockets):
            if existing.user_id == user_id:
                # Replace the participant's older socket (one per participant).
                sockets.remove(existing)
                _schedule_close(existing)
        sockets.append(entry)


def unregister(workspace_id: str, websocket: WebSocket) -> None:
    with _registry_lock:
        sockets = _registry.get(str(workspace_id), [])
        _registry[str(workspace_id)] = [e for e in sockets if e.websocket is not websocket]


def publish(frame: dict, workspace_id: str) -> int:
    """Fan out one revision frame. Delivery is best-effort: dead sockets are
    pruned and clients converge via reconnect + fetch (§6.3 step 9)."""
    with _registry_lock:
        entries = list(_registry.get(str(workspace_id), []))
    delivered = 0
    for entry in entries:
        try:
            future = asyncio.run_coroutine_threadsafe(entry.websocket.send_json(frame), entry.loop)
            future.result(timeout=_SEND_TIMEOUT_S)
            delivered += 1
        except Exception:  # noqa: BLE001 - a dead socket must never break the writer
            logger.debug("dropping dead notification socket workspace=%s", workspace_id)
            unregister(workspace_id, entry.websocket)
    return delivered


def close_workspace_sockets(workspace_id: str, user_id: str | None = None) -> int:
    """Close sockets after revocation or the submission fence. Called after
    the caller's commit; revocation linearized under the workspace mutex, so
    no later frames are generated for the closed epoch."""
    with _registry_lock:
        entries = list(_registry.get(str(workspace_id), []))
        if user_id is None:
            _registry.pop(str(workspace_id), None)
        else:
            remaining = [e for e in entries if e.user_id != user_id]
            entries = [e for e in entries if e.user_id == user_id]
            _registry[str(workspace_id)] = remaining
    for entry in entries:
        _schedule_close(entry)
    return len(entries)


def _schedule_close(entry: _SocketEntry) -> None:
    with contextlib.suppress(Exception):  # the socket may already be gone
        asyncio.run_coroutine_threadsafe(entry.websocket.close(code=4401), entry.loop)


def live_socket_count(workspace_id: str) -> int:
    with _registry_lock:
        return len(_registry.get(str(workspace_id), []))


def socket_lease_binding(claims: dict) -> bool:
    """A notification connection must carry a lease for an editable level and
    respect the configured TTL floor so half-expired leases cannot linger."""
    return int(claims.get("lvl", 0)) >= 3 and int(claims.get("we", 0)) >= 1 and settings.workspace_lease_ttl_s > 0
