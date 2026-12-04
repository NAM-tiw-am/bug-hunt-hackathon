"""Structured side-quest content model for the Level 3 stage (ADM-GAP-06D).

The side quest is authored as a VERSIONED revision: an organizer creates a
draft revision in the console (or imports a prepared content package),
previews it as participant and reviewer, and publishes it with an audited
reason. Publishing freezes the revision row (append-only guard trigger in
migration 0030) and copies the participant-visible slice into the Level 3
stage config under the ``sidequest`` key, where the existing gate-checked
workspace entry (``routers/levels.py``) delivers it.

Trust boundaries (AGENTS.md invariants):

- This module is participant-adjacent content ONLY. It never touches the
  ``gt`` schema, never stores or returns flag plaintext, answer keys or
  hidden tests, and never changes a scoring value: the side-quest scoring
  path stays ``sidequest.award_units`` + ``sidequest.cap_points_per_team_per_stage``
  in the frozen event config (docs/SCORING_MODEL.md section 4).
- Evaluation modes are restricted to modes that actually exist today
  (manual reviewer decision, organizer-recorded test result). An automated
  mode is deliberately NOT acceptable while its runner is unimplemented and
  untested (ADR-010); claiming one would promise participants something the
  platform cannot do.

Pure functions here (validation, canonicalization, fingerprinting, view
slicing) are shared by the admin router, the readiness gate and the tests,
so the console, the gate and the frozen package all agree on one schema.
"""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# Bump when the content schema changes shape; revisions record the schema
# version they were authored against so a reader can tell which shape it has.
SIDEQUEST_CONTENT_SCHEMA_VERSION = 1

# Stage statuses that allow publishing a revision into the frozen stage
# config. Once the Level 3 stage has started (active/paused) participants are
# already working against the published content, and after it has ended the
# recorded scores would no longer match what participants saw: a mid-run or
# post-run mutation is rejected, so corrections go into a new revision and
# publishing happens only before the level starts ("never silently mutate a
# live rubric").
PUBLISHABLE_STAGE_STATUSES = frozenset({"draft", "sealed", "armed"})

# Upper bound for one free-text list entry (allowed file, deliverable, review
# state). These strings ship verbatim in the participant workspace payload,
# so a revision cannot carry an unbounded item.
_MAX_LIST_ITEM_LENGTH = 200

EvaluationMode = Literal["manual_review", "organizer_test_result"]
DeadlineMode = Literal["level_window", "explicit"]
SidequestScope = Literal["individual", "team"]
LatePolicy = Literal["not_accepted", "grace_window"]

# Automated evaluation belongs to the future isolated runner (ADR-010). The
# schema keeps the mode out of the accepted set entirely, so no organizer can
# publish a promise the platform cannot keep; the message names the reason.
_EVALUATION_MODE_AUTOMATED_HINT = (
    "Automated side-quest evaluation is not available: its runner is not "
    "implemented and tested (ADR-010). Record test results with "
    "'organizer_test_result' or decide the quest with 'manual_review'."
)


class RubricCriterion(BaseModel):
    """One reviewer-facing rubric line of a side-quest revision.

    Guidance text only: the ledger path for side-quest points is the frozen
    SQ-1..SQ-8 award mapping plus the per-team cap, so a criterion carries no
    points value that could be mistaken for a scoring policy change.
    """

    model_config = ConfigDict(extra="forbid")

    criterion: str = Field(min_length=1, max_length=200)
    guidance: str = Field(min_length=1, max_length=2000)


class SidequestContent(BaseModel):
    """The full authored side-quest document (ADM-GAP-06D field set).

    ``rubric``, ``rubric_notes`` and ``review_states`` are reviewer-facing;
    ``participant_view`` slices them out of what participants see.
    """

    model_config = ConfigDict(extra="forbid")

    schema_version: int = SIDEQUEST_CONTENT_SCHEMA_VERSION

    title: str = Field(min_length=1, max_length=200)
    participant_instructions: str = Field(min_length=1, max_length=20000)
    objective: str = Field(min_length=1, max_length=2000)
    allowed_files: list[str] = Field(min_length=1, max_length=50)
    deliverables: list[str] = Field(min_length=1, max_length=20)
    deadline_mode: DeadlineMode
    explicit_deadline: str | None = None
    max_points: Decimal = Field(gt=0, le=Decimal("100000"))
    # Kept as a plain str so the rejection message can name WHY the automated
    # mode is unacceptable; the after-validator below enforces the allow-list.
    evaluation_mode: str
    scope: SidequestScope
    eligibility: str = Field(min_length=1, max_length=2000)
    max_submissions: int = Field(default=1, ge=1, le=100)
    late_policy: LatePolicy
    review_states: list[str] = Field(min_length=1, max_length=12)
    appeal_handling: str = Field(min_length=1, max_length=2000)
    rubric: list[RubricCriterion] = Field(min_length=1, max_length=20)
    rubric_notes: str | None = Field(default=None, max_length=5000)

    @field_validator("title", "objective", "eligibility", "appeal_handling", "participant_instructions")
    @classmethod
    def _strip_nonempty(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("must not be blank")
        return stripped

    @field_validator("allowed_files", "deliverables", "review_states")
    @classmethod
    def _strip_list_items(cls, items: list[str]) -> list[str]:
        cleaned = [item.strip() for item in items]
        if any(not item for item in cleaned):
            raise ValueError("items must not be blank")
        if any(len(item) > _MAX_LIST_ITEM_LENGTH for item in cleaned):
            raise ValueError(f"items must be at most {_MAX_LIST_ITEM_LENGTH} characters")
        if len(set(cleaned)) != len(cleaned):
            raise ValueError("items must not repeat")
        return cleaned

    @field_validator("max_points")
    @classmethod
    def _two_decimals(cls, value: Decimal) -> Decimal:
        # The score ledger stores NUMERIC(10,2); a published promise with
        # more precision than the ledger can carry would never match what a
        # team actually sees on the scoreboard.
        if -value.as_tuple().exponent > 2:  # type: ignore[union-attr]
            raise ValueError("at most two decimal places")
        return value

    @model_validator(mode="after")
    def _deadline_matches_mode(self) -> "SidequestContent":
        if self.deadline_mode == "explicit":
            if not (self.explicit_deadline or "").strip():
                raise ValueError("explicit_deadline is required when deadline_mode is 'explicit'")
        elif self.explicit_deadline is not None:
            raise ValueError("explicit_deadline must be null when deadline_mode is 'level_window'")
        return self

    @model_validator(mode="after")
    def _reject_automated_evaluation(self) -> "SidequestContent":
        # The mode allow-list is enforced here (not as a pydantic Literal) so
        # the one mode organizers are most likely to reach for gets a message
        # that names the reason instead of a bare enum error.
        if self.evaluation_mode not in ("manual_review", "organizer_test_result"):
            raise ValueError(_EVALUATION_MODE_AUTOMATED_HINT)
        return self


def canonical_content(content: dict) -> str:
    """Canonical JSON text of a content document (sorted keys, compact)."""
    return json.dumps(content, sort_keys=True, separators=(",", ":"), allow_nan=False)


def content_fingerprint(content: dict) -> str:
    """sha256 over the canonical content; detects drift and tampering.

    The fingerprint is provenance metadata only: recomputing it after a
    content change records WHICH revision ran with the event and never
    implies a scoring change (award units and caps stay frozen in the event
    config, docs/SCORING_MODEL.md section 4).
    """
    return "sha256:" + hashlib.sha256(canonical_content(content).encode()).hexdigest()


def participant_view(content: dict) -> dict:
    """The participant-visible slice of a content document.

    Reviewer-facing material (the rubric, its notes and the review states)
    stays out of participant payloads and out of the frozen stage-config
    copy, so the gated workspace entry can forward the block verbatim
    without a leak path for reviewer guidance.
    """
    return {key: value for key, value in content.items() if key not in ("rubric", "rubric_notes", "review_states")}


def stage_config_block(content: dict, version_no: int, published_at) -> dict:
    """The frozen ``sidequest`` block published into the Level 3 stage config.

    Carries the participant-visible content plus the provenance the readiness
    gate re-verifies (revision version, freeze time, content fingerprint).
    The fingerprint covers exactly the participant slice the block ships (the
    gate recomputes it from the block alone); the revision row keeps a
    separate fingerprint over the full authored document, rubric included.
    """
    shipped = participant_view(content)
    return {
        "version": int(version_no),
        "published_at": published_at if isinstance(published_at, str) else published_at.isoformat(),
        "content_fingerprint": content_fingerprint(shipped),
        "content": shipped,
    }


def validate_stage_config_sidequest(block: object) -> list[str]:
    """Named problems with a stage-config ``sidequest`` block, or [] if valid.

    Shared by the live-transition readiness gate so the console, the frozen
    package and the gate agree on one completeness rule: the block must carry
    its revision version, publish time and a content fingerprint that matches
    the participant-visible content it ships, and that content must hold every
    required participant-visible field with a usable value.
    """
    problems: list[str] = []
    if not isinstance(block, dict):
        return ["sidequest block must be an object"]
    if (
        not isinstance(block.get("version"), int)
        or isinstance(block.get("version"), bool)
        or block["version"] < 1
    ):
        problems.append("sidequest block is missing its revision version")
    published_at = block.get("published_at")
    if not (isinstance(published_at, str) and published_at.strip()):
        problems.append("sidequest block is missing its publish time")
    fingerprint = block.get("content_fingerprint")
    content = block.get("content")
    if not isinstance(content, dict):
        problems.append("sidequest block is missing its published content object")
        return problems
    expected = content_fingerprint(content)
    if fingerprint != expected:
        problems.append(
            "sidequest block content fingerprint does not match its content "
            f"(recorded {fingerprint!r}, recomputed {expected!r})"
        )
    missing = _missing_participant_fields(content)
    if missing:
        problems.append("sidequest published content is missing required fields: " + ", ".join(missing))
    return problems


def _missing_participant_fields(content: dict) -> list[str]:
    required = (
        "title",
        "participant_instructions",
        "objective",
        "allowed_files",
        "deliverables",
        "deadline_mode",
        "max_points",
        "evaluation_mode",
        "scope",
        "eligibility",
        "max_submissions",
        "late_policy",
        "appeal_handling",
    )
    missing = []
    for key in required:
        value = content.get(key)
        if value is None or (isinstance(value, str) and not value.strip()):
            missing.append(key)
        if isinstance(value, (list, dict)) and not value:
            missing.append(key)
    return missing


def drift_between_revision_and_stage_config(revision_content: dict, stage_block: object) -> list[str]:
    """Problems where the frozen stage-config copy drifted from its revision.

    The published revision row is the authoring record of truth; the stage
    config copy is what participants are served. If the two disagree (a hand
    edit of the frozen config, a lost publish step), the readiness gate must
    name it instead of serving content nobody reviewed. Structural problems
    inside the block itself are reported by ``validate_stage_config_sidequest``;
    this check is only the revision-vs-config comparison.
    """
    if not isinstance(stage_block, dict):
        return ["the Level 3 stage config carries no published side-quest block"]
    shipped = stage_block.get("content")
    expected = participant_view(revision_content)
    if shipped != expected:
        return ["the published side-quest revision content does not match the frozen stage-config copy"]
    return []


def scoring_consistency_problems(content: dict, frozen_sidequest_config: object) -> list[str]:
    """Problems where the authored max_points contradicts the frozen scoring.

    The published ``max_points`` is the promise participants see; the frozen
    ``sidequest.cap_points_per_team_per_stage`` is what the ledger actually
    enforces (SCORING_MODEL.md section 4). Publishing a promise that differs
    from the enforced cap would tell teams they can earn points the ledger
    will never pay, so publishing fails closed and names both values. The
    cap itself is owner-ratified scoring configuration (KNOWN_GAPS item 2):
    this module never edits it.
    """
    problems: list[str] = []
    if not isinstance(frozen_sidequest_config, dict):
        return ["the event config carries no frozen sidequest scoring block"]
    cap = frozen_sidequest_config.get("cap_points_per_team_per_stage")
    if cap is None:
        return ["the event config carries no frozen sidequest cap_points_per_team_per_stage"]
    declared = content.get("max_points")
    try:
        declared_value = Decimal(str(declared))
        cap_value = Decimal(str(cap))
    except (ArithmeticError, ValueError, TypeError):
        return ["side-quest max_points or the frozen cap is not a finite number"]
    if declared_value != cap_value:
        problems.append(
            f"published max_points {declared_value} does not equal the frozen "
            f"sidequest.cap_points_per_team_per_stage {cap_value}; scoring values are "
            "owner-ratified event configuration (KNOWN_GAPS item 2), update the event config first"
        )
    return problems
