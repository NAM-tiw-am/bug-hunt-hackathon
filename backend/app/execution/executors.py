"""Executor abstraction for the isolated execution path (v3.6 spec §11.3).

Two implementations behind one interface:

- :class:`PodmanProfile` - the §11.3 rootless Podman isolation profile: fresh
  container per attempt, ``--network=none``, read-only rootfs, all
  capabilities dropped, ``no-new-privileges``, default seccomp, cgroup v2
  (1 CPU, 1 GiB RAM, 128 PIDs), tmpfs ``/tmp``, non-root UID, no docker
  socket / host mounts, wall limit, capped output with truncation marker.
- :class:`SubprocessSandboxTestDouble` - a dev/CI double with the SAME
  lease/timeout/output-cap semantics but NO real isolation. It refuses to run
  unless ``settings.allow_insecure_local_runner`` is True AND
  ``settings.environment != "production"`` (fail closed, ADR-010 lineage).

Selection happens through ``settings.execution_executor``. Both run an
attempt synchronously and return an :class:`AttemptResult`; cancellation is
 cooperative through the running-attempt registry (grace period, then kill,
 cleanup deadline §12.4).
"""

from __future__ import annotations

import contextlib
import shutil
import signal
import subprocess  # nosec B404 - fixed-arg forms only, never a shell
import threading
import time
from dataclasses import dataclass, field

from ..config import settings
from ..errors import ApiError

# Visible truncation marker appended when the output cap is exceeded (§10.5).
TRUNCATION_MARKER = "\n...[output truncated]...\n"


@dataclass
class AttemptRequest:
    """Everything one attempt needs; no database credential ever travels here."""

    job_id: str
    attempt_number: int
    lease_id: str
    nonce: str
    artifact_ref: str  # internal artifact-scoped reference (§8/§9 step 3)
    toolchain_profile_id: str
    image_ref: str  # name@digest; empty = dev double default command
    command: list[str]
    wall_limit_s: int
    output_cap_bytes: int
    env: dict[str, str] = field(default_factory=dict)  # allowlist only (§10.3)
    cwd: str = "/"


@dataclass
class AttemptResult:
    exit_code: int | None
    output_text: str
    output_truncated: bool
    timed_out: bool
    cancelled: bool = False
    started_at: float = 0.0
    ended_at: float = 0.0
    image_digest: str = ""
    container_config_hash: str = ""
    resource_use: dict = field(default_factory=dict)


# job_id -> running Popen (cancellation registry; §10.4 cancellation bound to
# execution_job_id/lease_id/nonce is validated by the control plane before
# this registry is consulted).
_ACTIVE_ATTEMPTS: dict[str, subprocess.Popen] = {}
_REGISTRY_LOCK = threading.Lock()


def _cap_output(raw: bytes, cap_bytes: int) -> tuple[str, bool]:
    truncated = len(raw) > cap_bytes
    text = raw[:cap_bytes].decode("utf-8", "replace")
    if truncated:
        text = text + TRUNCATION_MARKER
    return text, truncated


def _bounded_collect(proc: subprocess.Popen, request: AttemptRequest) -> tuple[bytes, bool, bool, int | None]:
    """Finding 6: bounded streaming read — NEVER an unbounded communicate().

    Reads at most output_cap_bytes + 1 bytes; on overflow the process is
    killed and reading STOPS (a fast producer cannot balloon the buffer). The
    wall limit is enforced by a watchdog thread that force-kills the process
    at the deadline, so a slow-drip producer cannot hold the read past the
    wall limit either. Returns (raw, truncated, timed_out, exit_code); the
    §10.5 truncation-marker semantics are unchanged."""
    limit = max(0, int(request.output_cap_bytes))
    cap_plus = limit + 1
    buf = bytearray()
    state = {"timed_out": False, "truncated": False}

    def _wall_kill() -> None:
        state["timed_out"] = True
        _terminate(proc, graceful_s=0)

    watchdog = threading.Timer(max(1, int(request.wall_limit_s)), _wall_kill)
    watchdog.start()
    try:
        while not state["timed_out"]:
            remaining = cap_plus - len(buf)
            if remaining <= 0:
                # cap+1 bytes seen: overflow — kill and stop reading.
                state["truncated"] = True
                _terminate(proc, graceful_s=0)
                break
            chunk = proc.stdout.read(min(65536, remaining))
            if not chunk:
                break
            buf.extend(chunk)
    finally:
        watchdog.cancel()
        try:
            proc.wait(timeout=settings.execution_cleanup_deadline_s)
        except (subprocess.TimeoutExpired, ProcessLookupError, ValueError):
            with contextlib.suppress(Exception):
                proc.kill()
    exit_code = None if state["timed_out"] else proc.returncode
    return bytes(buf), state["truncated"], state["timed_out"], exit_code


class Executor:
    """Interface shared by both implementations."""

    def run_attempt(self, request: AttemptRequest) -> AttemptResult:
        raise NotImplementedError

    def cancel(self, job_id: str, *, graceful_s: int = 2) -> bool:
        raise NotImplementedError


class PodmanProfile(Executor):
    """§11.3 isolation profile via rootless Podman (fallback VM / O18 laptops)."""

    def __init__(self, *, uid: int = 1000, tmpfs_size: str = "64m", binary: str = "podman"):
        self.uid = uid
        self.tmpfs_size = tmpfs_size
        self.binary = binary

    def container_args(self, request: AttemptRequest) -> list[str]:
        """The exact §11.3 flag set, testable without a container runtime."""
        if "@" not in request.image_ref:
            # §9 step 7: the image is referenced by immutable digest. An
            # unpinned image never runs (no silent environment change, §9).
            raise ApiError("TOOLCHAIN_UNAVAILABLE", details={"reason": "image is not pinned by digest"})
        return [
            self.binary,
            "run",
            "--rm",
            "--network=none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--security-opt=seccomp=default",
            "--pids-limit=128",
            "--memory=1073741824",  # 1 GiB (cgroup v2)
            "--cpus=1",
            f"--tmpfs=/tmp:rw,size={self.tmpfs_size},noexec",
            f"--user={self.uid}",
            "--userns=auto",
            "--cgroupns=private",
            "--cgroups=split",
            # Read-only bind mounts ONLY for verified artifact bytes and the
            # authorized hashed bundle (§11.3). No host repo/home/socket/secret.
            f"-v={request.artifact_ref}:/workspace:ro",
            "-e=HOME=/tmp",
            "--ulimit=core=0",  # core dumps disabled
            request.image_ref,
            *request.command,
        ]

    def run_attempt(self, request: AttemptRequest) -> AttemptResult:
        args = self.container_args(request)
        if shutil.which(self.binary) is None:
            raise ApiError("EXECUTION_UNAVAILABLE", details={"reason": "podman binary not available"})
        started = time.monotonic()
        proc = subprocess.Popen(  # nosec B603 - fixed list from container_args, no shell
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            cwd=None,
        )
        with _REGISTRY_LOCK:
            _ACTIVE_ATTEMPTS[request.job_id] = proc
        try:
            # finding 6: bounded streaming read; never an unbounded buffer.
            raw, truncated, timed_out, exit_code = _bounded_collect(proc, request)
        finally:
            with _REGISTRY_LOCK:
                _ACTIVE_ATTEMPTS.pop(request.job_id, None)
        output = _cap_output(raw, request.output_cap_bytes)[0]
        return AttemptResult(
            exit_code=exit_code,
            output_text=output,
            output_truncated=truncated,
            timed_out=timed_out,
            started_at=started,
            ended_at=time.monotonic(),
            image_digest=request.image_ref.split("@", 1)[1],
            container_config_hash=_config_hash(request),
            resource_use={"wall_s": round(time.monotonic() - started, 3)},
        )

    def cancel(self, job_id: str, *, graceful_s: int = 2) -> bool:
        with _REGISTRY_LOCK:
            proc = _ACTIVE_ATTEMPTS.get(job_id)
        if proc is None:
            return False
        _terminate(proc, graceful_s=graceful_s)
        return True


def _terminate(proc: subprocess.Popen, *, graceful_s: int) -> None:
    """§12.4: graceful termination first, then forced kill; cleanup bounded."""
    try:
        proc.send_signal(signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=graceful_s)
    except subprocess.TimeoutExpired:
        with _REGISTRY_LOCK:
            pass
        try:
            proc.kill()
            proc.wait(timeout=settings.execution_cleanup_deadline_s)
        except (subprocess.TimeoutExpired, ProcessLookupError):
            pass


def _config_hash(request: AttemptRequest) -> str:
    import hashlib
    import json

    payload = json.dumps(
        {
            "image": request.image_ref,
            "cmd": request.command,
            "env": sorted(request.env.items()),
            "wall_s": request.wall_limit_s,
            "cap": request.output_cap_bytes,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class SubprocessSandboxTestDouble(Executor):
    """DEV/CI double: same lease/timeout/output-cap semantics, no isolation.

    Refuses to run unless allow_insecure_local_runner=True AND
    environment != production. Used by the test suite and local rehearsal of
    the queue semantics only - never on a live deployment (ADR-010).
    """

    def __init__(self, *, python_bin: str | None = None):
        self.python_bin = python_bin or shutil.which("python3") or "python3"

    def _require_gate(self) -> None:
        if not (settings.allow_insecure_local_runner and settings.environment != "production"):
            raise ApiError(
                "EXECUTION_DISABLED",
                message="The local subprocess test double is disabled; enable allow_insecure_local_runner in a non-production environment.",
            )

    def run_attempt(self, request: AttemptRequest) -> AttemptResult:
        self._require_gate()
        started = time.monotonic()
        proc = subprocess.Popen(  # nosec B603 - argv list, no shell
            request.command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            env={"PATH": "/usr/bin:/bin", **{k: v for k, v in request.env.items() if k == k and v == str(v) and k not in ("LD_PRELOAD",)}},
        )
        with _REGISTRY_LOCK:
            _ACTIVE_ATTEMPTS[request.job_id] = proc
        try:
            # finding 6: bounded streaming read; never an unbounded buffer.
            raw, truncated, timed_out, exit_code = _bounded_collect(proc, request)
        finally:
            with _REGISTRY_LOCK:
                _ACTIVE_ATTEMPTS.pop(request.job_id, None)
        output = _cap_output(raw, request.output_cap_bytes)[0]
        return AttemptResult(
            exit_code=exit_code,
            output_text=output,
            output_truncated=truncated,
            timed_out=timed_out,
            started_at=started,
            ended_at=time.monotonic(),
            image_digest="dev-double",
            container_config_hash=_config_hash(request),
            resource_use={"wall_s": round(time.monotonic() - started, 3)},
        )

    def cancel(self, job_id: str, *, graceful_s: int = 2) -> bool:
        with _REGISTRY_LOCK:
            proc = _ACTIVE_ATTEMPTS.get(job_id)
        if proc is None:
            return False
        _terminate(proc, graceful_s=graceful_s)
        return True


def get_executor():
    """Settings-selected executor (§11.3 profile vs dev double)."""
    choice = settings.execution_executor
    if choice == "podman":
        return PodmanProfile()
    if choice == "subprocess_sandbox":
        return SubprocessSandboxTestDouble()
    raise ApiError("EXECUTION_DISABLED", details={"executor": choice})
