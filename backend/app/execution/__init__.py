"""v3.6 execution control plane package (spec §10-§13).

Submodules:
- :mod:`app.execution.control`    - durable queue, leases, dispatch, result
                                    validation, capacity state machine (§12.4-§12.7, §13).
- :mod:`app.execution.judging`    - two-pass deterministic judging + receipts (§9, §13.3).
- :mod:`app.execution.practice`   - bounded pre-defined command runner + sessions (§10.0-§10.6).
- :mod:`app.execution.advisory`   - dormant external advisory queue (§12.8-§12.9).
- :mod:`app.execution.executors`  - PodmanProfile + SubprocessSandboxTestDouble (§11.3).
- :mod:`app.execution.health`     - organizer health/observability (§15.5).
"""

from . import advisory, control, executors, health, judging, practice  # noqa: F401
