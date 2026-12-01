# Data Model and Relationships

Source: `backend/migrations/*.sql` (0001–0019), cross-checked with `backend/app/models_app.py`, `models_gt.py`, router queries and `docs/DATA_MODEL.md`. Diagram-in-text; FK arrows read "→". All PKs are UUID except where noted.

## 1. Core entity map

```
tenants (slug UNIQUE)
  └─→ events [tenant_id]
        ├─→ stages [event_id]  (UNIQUE event_id+kind+ordinal, 0004)
        │      ├─→ stage_transitions [stage_id, actor_id→users]
        │      ├─→ time_adjustments [stage_id, user_id→users, created_by→users]
        │      └─→ leaderboard_snapshots [event_id, stage_id]
        ├─→ challenge_versions [event_id]  (UNIQUE event_id+slug+version)
        │      ├─→ challenge_files [challenge_version_id]  (UNIQUE version+path)
        │      ├─→ challenge_file_lines [challenge_version_id]
        │      ├─→ assignments [event_id, stage_id, challenge_version_id, team_id?]
        │      └─→ (gt side, no FK) gt_bugs, gt_flags, gt_revisions
        ├─→ event_config_revisions [event_id, created_by→users]
        ├─→ rules_documents [event_id]  (UNIQUE event_id+version)
        ├─→ readiness_items [event_id]  (UNIQUE event_id+key)
        ├─→ announcements [event_id, created_by→users]
        ├─→ exports [event_id, created_by→users]
        ├─→ teams [event_id]  (join_code UNIQUE)
        │      ├─→ team_members [team_id, user_id]  (UNIQUE pair; is_lead, 0003)
        │      ├─→ team_repo_choices [event_id, team_id UNIQUE, challenge_version_id, locked_by→users]
        │      └─→ repo_options [event_id, challenge_version_id]  (UNIQUE event+option_key)
        ├─→ award_claims [event_id, stage_id, team_id, submission_id]
        │      (UNIQUE stage+team+award_unit_id → the scoring exactly-once unit)
        ├─→ incidents [event_id, stage_id?, team_id, participant_id→users]  (0015)
        │      ├─→ incident_events [incident_id, ON DELETE CASCADE, actor_id?]
        │      ├─→ incident_notes [incident_id CASCADE, admin_id→users]
        │      └─→ warnings [incident_id?, event_id, team_id, participant_id?, admin_id→users]
        └─→ workspace_state [event_id, team_id, level_no]  (UNIQUE event+team+level, 0017)
               ├─→ workspace_revisions [workspace_id, actor_id→users]  (PK workspace+revision; client_change_id UNIQUE; append-only trigger)
               ├─→ workspace_receipts [workspace_id]  (PK client_change_id; UNIQUE workspace+revision; append-only trigger)
               └─→ workspace_snapshots [workspace_id]  (UNIQUE workspace+snapshot_revision; immutable trigger)

users [tenant_id]
  ├─→ sessions [user_id] → refresh_tokens [session_id, user_id; token_hash UNIQUE]
  ├─→ acceptances [user_id]  (UNIQUE user+rules_version)
  ├─→ participant_pointers [user_id UNIQUE, event_id, level_no, node]  (0003)
  ├─→ participant_progress [user_id, event_id, level_no; submission_id?]  (UNIQUE user+level)
  ├─→ level_drafts [author_id, event_id, level_no]  (UNIQUE author+level)
  ├─→ drafts [author_id, challenge_version_id]  (UNIQUE pair)   ← legacy draft representation
  └─→ submissions (author_id)

submissions  (central table; FKs tenant/event/stage/challenge_version/team?/author; UNIQUE author+idempotency_key; receipt_code UNIQUE)
  ├─→ submission_artifacts [submission_id?, owner_id, event_id, level_no]  (0003/0013)
  ├─→ review_items [submission_id, claimed_by→users?]  → reviews [submission_id, reviewer_id]
  ├─→ disputes [submission_id, team_id, resolved_by→users?]
  ├─→ submission_flag_results [submission_id]  (UNIQUE submission+flag_index, 0009)
  ├─→ submission_scores [submission_id UNIQUE, event/stage/team/author]
  ├─→ runner_evaluations [submission_id?, artifact_id?, challenge_version_id]  (0009)
  ├─→ award_claims.submission_id
  └─ 0018 fence columns: workspace_id→workspace_state, trigger_actor_id→users,
     plus materialization shell (materialization_state, artifact_sha256, ...)

score_ledger_entries  (append-only trigger, 0002; self-FK reverses_entry_id;
   partial UNIQUE submission+award_unit+component WHERE kind='award', 0005;
   0015 adds category + incident_id→incidents)

execution plane (0019):
toolchain_profiles ← execution_sessions [event, team, workspace?, created_by, toolchain_profile?]  (partial UNIQUE: one queued/active session per team)
execution_jobs [event, submission?, session?, team?, workspace?, toolchain_profile?] → execution_leases [job_id]  (partial UNIQUE: one active lease per job)
                                    → execution_results [job_id+attempt UNIQUE]
                                    → execution_job_events [job_id]
                                    → execution_provenance [job_id+attempt UNIQUE]
                                    → execution_output_index [job_id+seq UNIQUE]
execution_workers ← execution_worker_capabilities (PK worker+toolchain)
execution_workers ← execution_jobs.worker_id (NO FK — text id)
judging_passes [submission_id, job_id; UNIQUE submission+pass_label] → judging_verdicts [submission_id PK, pass_a_id, pass_b_id]
artifact_objects (content-addressed BYTEA) ; artifact_manifests [submission_id PK] → artifact_materializations [submission_id+attempt UNIQUE, append-only]
advisory_provider_registry → advisory_jobs [submission_id, provider_account?] → advisory_budget (PK provider)

jobs (queue) / outbox_events / feature_flags (0014, changed_by deliberately has NO FK) — machinery, not entity-linked

gt schema (gt_admin only): gt_bugs [challenge_version_id, level? (0010)] → gt_aliases, gt_locations, gt_test_cases (all FK bug_id);
   gt_flags [challenge_version_id, flag_key; UNIQUE version+flag_key (0005); UNIQUE version+code_hash];
   gt_revisions [challenge_version_id, revision_no] — NO FK to challenge_versions, NO unique on (version, revision_no)

audit.entries — standalone hash chain (prev_hash/hash, event_scope+seq); actor_id/entity_id have NO FKs (flexible audit of deleted entities)
```

## 2. Key relationship notes

- **award_unit_id is a soft link** (VARCHAR(80) on `award_claims` and `score_ledger_entries`): either a `gt.gt_bugs.code` or the UUID of the matching `gt.gt_flags` row (DATA_MODEL.md). There is no FK across schemas (app → gt is forbidden by the trust boundary), so match validity is application-enforced in `scoring.py`/`evaluator*.py`.
- **gt tables reference `challenge_versions` by column only** — `gt_bugs.challenge_version_id`, `gt_flags.challenge_version_id` have no FK (0001 created gt without FKs to app). Orphaned GT rows after a challenge version deletion are possible; the freeze/`frozen_at` workflow and GROUND_TRUTH_LOCKED guard are the mitigation.
- **Cross-schema duplication of challenge identity**: `events.slug`/`challenge_versions.slug` (app) vs `gt_revisions.payload` (gt) both encode challenge identity; the seed and `scripts/check_challenge_parity.py` keep them aligned.

## 3. Missing relationships / duplicated representations

1. **Two draft representations coexist**: `app.drafts` (author+challenge_version; used by submissions.py:568-615 for classic bug reports) and `app.level_drafts` (author+level_no; used by levels.py for the four-level flow, 0003). Same concept (per-author autosaved payload with optimistic version) modeled twice with different keys; nothing links them.
2. **`submissions.points_visible`/`matched_bug_code`/`feedback_released` duplicate derived state** that also lives in `submission_scores` (0009) and `judging_verdicts.feedback_released` (0019). Three tables can claim to know score/feedback visibility for one submission.
3. **`score_ledger_entries` vs `submission_scores`**: the ledger is authoritative; `submission_scores.total_points` is a materialized per-submission rollup with `is_team_best`. Rebuild-from-ledger is possible but no code path reconciles drift between the two.
4. **Execution plane FK gaps** (0019): `execution_jobs.worker_id`, `execution_leases.worker_id`, `execution_results.lease_id`/`job_id`-adjacent references, and `challenge_commands.created_by` are TEXT/UUID columns without FK constraints, unlike every other table in the chain.
5. **`gt_revisions` missing constraints**: no FK to challenge version and no UNIQUE (challenge_version_id, revision_no) — duplicate revision numbers are representable (0001, gt block).
6. **`incidents.stage_id`/`participant_id` and `warnings.participant_id` nullable** while `team_id` is NOT NULL — a participant-scoped incident can exist without the participant row, which weakens the (participant, type, detected_at) coalescing index guarantee (0015).
7. **`award_claims` links (event, stage, team, submission, award_unit)** but not the level: with four levels sharing one challenge catalog, the level dimension of an award is only recoverable via `submissions` join (0010's level scoping on gt_bugs).
8. **`exports` is a defined-but-barely-used relationship**: `admin.py:2642` does insert into it now, but most export endpoints return CSV directly (DATA_MODEL.md flagged this as unused; partially remediated).
9. **`audit.entries` deliberately unlinked** (no FKs) — acceptable for an audit chain that must survive entity deletion, but means entity_id strings are the only lineage and are unvalidated.
10. **`users.email` uniqueness is global** (`ix_app_users_email` on email alone, 0001) while the model is multi-tenant — a relationship-level constraint that conflicts with the tenancy model if a second tenant ever appears.
