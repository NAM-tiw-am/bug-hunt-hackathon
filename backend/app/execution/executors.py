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
import json
import shutil
import signal
import subprocess  # nosec B404 - fixed-arg forms only, never a shell
import threading
import time
from dataclasses import dataclass, field

from ..config import is_production as config_is_production
from ..config import settings
from ..errors import ApiError

# Visible truncation marker appended when the output cap is exceeded (§10.5).
TRUNCATION_MARKER = "\n...[output truncated]...\n"

# Finding (per_test/points contract): optional judge block keys a runner may
# emit inside its JSON result line. Anything else in that JSON object is
# ignored; the attempt flags (exit/timeout/cancelled/truncated) always come
# from the executor itself, never from the block.
JUDGE_BLOCK_KEYS = ("per_test", "points")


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
    # Finding (artifact resolver): the RESOLVED host directory of the attempt's
    # input bundle (files written out of the content-addressed store or the
    # workspace reconstruction). Logical ``artifact:``/``workspace:`` references
    # are resolved by the dispatch path (control.resolve_attempt_bundle) and
    # are NEVER mounted directly.
    bundle_host_dir: str | None = None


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
    # Finding (per_test/points contract): the validated judge block parsed from
    # the runner's JSON result (None = flags-only result).
    structured_output: dict | None = None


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
    """Finding 6: bounded streaming read  -  NEVER an unbounded communicate().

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
                # cap+1 bytes seen: overflow  -  kill and stop reading.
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


def validate_judge_block(block: dict) -> dict | None:
    """Finding (per_test/points contract): validate the optional judge block a
    runner may emit in its JSON result.

    ``points`` must be an int >= 0 (bools rejected); ``per_test`` must be a
    non-empty dict whose values are dicts carrying a non-empty ``verdict``
    string. An invalid key is DROPPED and the valid ones kept; if nothing
    validates, None is returned and the attempt stays a flags-only result."""
    out: dict = {}
    if "points" in block:
        pts = block["points"]
        if isinstance(pts, int) and not isinstance(pts, bool) and pts >= 0:
            out["points"] = pts
    if "per_test" in block:
        pt = block["per_test"]
        if (
            isinstance(pt, dict)
            and pt
            and all(isinstance(v, dict) and isinstance(v.get("verdict"), str) and v.get("verdict") for v in pt.values())
        ):
            out["per_test"] = pt
    return out or None


def parse_judge_block(output_text: str) -> dict | None:
    """Finding (per_test/points contract): extract the judge block from the
    runner output.

    The runner may emit ONE JSON object anywhere in its output (the shipped
    convention: the last line). Only objects carrying one of the judge keys are
    considered; a malformed or non-JSON tail is ignored, never fatal - the
    executor flags are always authoritative."""
    for line in reversed((output_text or "").splitlines()):
        line = line.strip()
        if not (line.startswith("{") and line.endswith("}")):
            continue
        try:
            block = json.loads(line)
        except ValueError:
            continue
        if isinstance(block, dict) and any(k in block for k in JUDGE_BLOCK_KEYS):
            return validate_judge_block(block)
    return None


class Executor:
    """Interface shared by both implementations."""

    def run_attempt(self, request: AttemptRequest) -> AttemptResult:
        raise NotImplementedError

    def cancel(self, job_id: str, *, graceful_s: int = 2) -> bool:
        raise NotImplementedError


def legacy_host_path_contained(path: str) -> bool:
    """Containment gate for the legacy direct-host-path input form (finding).

    A raw absolute path in ``input_reference``/``artifact_ref`` is only a
    legacy dev/rehearsal convenience. To keep the executor from bind-mounting
    arbitrary host locations (``/``, ``/etc``, the host repo), the RESOLVED
    path must stay inside the configured attempt-bundle base directory or the
    artifact storage directory; everything else is rejected as unresolvable.
    """
    import pathlib

    try:
        resolved = pathlib.Path(path).resolve()
    except OSError:
        return False
    bases: list[pathlib.Path] = []
    bundle_base = str(getattr(settings, "execution_bundle_tmp_dir", "") or "")
    if bundle_base:
        bases.append(pathlib.Path(bundle_base))
    artifact_base = str(getattr(settings, "artifact_storage_dir", "") or "")
    if artifact_base:
        bases.append(pathlib.Path(artifact_base))
    else:
        # mirror storage._base_dir(): the D0 default artifact store
        bases.append(pathlib.Path(__file__).resolve().parent.parent.parent / "data" / "artifacts")
    for base in bases:
        try:
            base_resolved = base.resolve()
        except OSError:
            continue
        if resolved == base_resolved or base_resolved in resolved.parents:
            return True
    return False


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
        # Finding (artifact resolver): the bind source is the RESOLVED host
        # bundle directory, never a logical reference. A direct host path in
        # artifact_ref is tolerated as the legacy dev/rehearsal form ONLY when
        # it resolves inside the authorized bundle/artifact base directories.
        source = request.bundle_host_dir
        if not source:
            if request.artifact_ref.startswith("/") and legacy_host_path_contained(request.artifact_ref):
                source = request.artifact_ref
            else:
                raise ApiError(
                    "VALIDATION_ERROR",
                    details={"artifact_ref": "logical artifact reference was not resolved to a host bundle directory"},
                )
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
            f"-v={source}:/workspace:ro",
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
            structured_output=parse_judge_block(output),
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
        # Finding (artifact resolver): the last invocation is recorded so tests
        # can assert the resolved bundle directory is actually used.
        self.last_invocation: dict | None = None

    def _require_gate(self) -> None:
        # REM-002 review M-12: normalized production check — a capitalized
        # ENVIRONMENT must not silently re-enable the local subprocess double.
        if not (settings.allow_insecure_local_runner and not config_is_production()):
            raise ApiError(
                "EXECUTION_DISABLED",
                message="The local subprocess test double is disabled; enable allow_insecure_local_runner in a non-production environment.",
            )

    def run_attempt(self, request: AttemptRequest) -> AttemptResult:
        self._require_gate()
        started = time.monotonic()
        # Finding (artifact resolver): the resolved bundle directory IS the
        # attempt's working directory (the dev double analog of the read-only
        # /workspace bind mount in the §11.3 podman profile).
        cwd = request.bundle_host_dir or None
        proc = subprocess.Popen(  # nosec B603 - argv list, no shell
            request.command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            cwd=cwd,
            env={
                "PATH": "/usr/bin:/bin",
                **{k: v for k, v in request.env.items() if isinstance(v, str) and k not in ("LD_PRELOAD",)},
            },
        )
        self.last_invocation = {"argv": list(request.command), "cwd": cwd, "bundle_host_dir": request.bundle_host_dir}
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
            structured_output=parse_judge_block(output),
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
