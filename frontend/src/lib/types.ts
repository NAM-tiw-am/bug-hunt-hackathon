// API payload shapes, verified against backend/app/routers/*.py.

export type Role = 'participant' | 'reviewer' | 'organizer' | 'admin'

export interface User {
  id: string
  email: string
  name: string
  role: Role
}

export interface Team {
  id: string
  name: string
  join_code: string
  event_id: string
  slug: string
  event_status: string
}

export interface Me extends User {
  team: Team | null
  rules_accepted: boolean
  rules_version: number | null
}

export interface LoginResponse {
  access_token: string
  expires_at: string
  server_time: string
  user: User
}

export interface SessionInfo {
  id: string
  created_at: string
  last_seen_at: string
  device: string
}

export interface PublicEvent {
  slug: string
  name: string
  status: string
  starts_at: string | null
  ends_at: string | null
  timezone: string
  duration_minutes: number
  max_participants: number
  max_teams: number
  rules_version: number
  format: Record<string, unknown>
}

export interface PublicRules {
  version: number
  body_markdown: string
  frozen_at: string | null
  event_name: string
}

export interface TimeResponse {
  server_time_ms: number
  server_time: string
}

export type StageStatus =
  | 'draft'
  | 'sealed'
  | 'armed'
  | 'active'
  | 'paused'
  | 'ended'
  | 'evaluating'
  | 'released'
  | 'final'

export interface RoundState {
  id: string
  name: string
  kind: string
  status: StageStatus
  event_status: string
  starts_at: string | null
  ends_at_effective: string | null
  grace_seconds: number
  paused: boolean
}

export interface StateResponse {
  server_time: string
  round: RoundState | null
  rules_version?: number
  announcements_version: number
  leaderboard_version?: number
  leaderboard_visibility: string
}

export interface ConfigResponse {
  stage_id: string
  grace_seconds: number
  runner_enabled: boolean
  ai_assessment_enabled: boolean
  scoring_weights: Record<string, number>
  ctf_bonus_cap_points?: number | null
  limits: Record<string, unknown>
  schedule: { phase: string; duration_minutes: number }[]
}

export interface ChallengeFile {
  path: string
  lang: string
  size_bytes: number
  line_count: number
}

export interface Assignment {
  challenge_id: string
  slug: string
  title: string
  version: number
  instructions_markdown: string
  repo_url: string | null
  codespace_url: string | null
  stage_id: string
  stage_status: StageStatus
  files: ChallengeFile[]
}

export interface FileContent {
  path: string
  lang: string
  content: string
  line_count: number
  sha256: string
}

export interface SearchHit {
  path: string
  line_number: number
  text: string
}

export type SubmissionKind = 'bug_report' | 'ctf_flag'
export type Severity = 'low' | 'medium' | 'high' | 'critical'

export interface Receipt {
  submission_id: string
  receipt_code: string
  received_at: string
  status: string
  replay: boolean
  team_id: string | null
}

export interface SubmissionRow {
  id: string
  kind: SubmissionKind
  title: string
  file_path: string | null
  line_start: number | null
  line_end: number | null
  category: string | null
  receipt_code: string
  received_at: string
  flag_code: string | null
  status: string
  matched_bug_code?: string | null
  points_visible?: number | null
}

export interface SubmissionDetail extends SubmissionRow {
  payload: Record<string, unknown>
  released: boolean
  matched_bug_code: string | null
  points: number | null
}

export interface DraftState {
  payload: Record<string, unknown>
  version: number
  updated_at: string | null
}

export interface Announcement {
  id: string
  severity: 'info' | 'warning' | 'critical'
  audience: string
  body: string
  author: string
  created_at: string
}

export interface LeaderboardRow {
  rank: number
  team_id: string
  team_name: string
  score: number
  invalid_reports: number
  last_accepted_at: string | null
}

export interface LeaderboardSnapshot {
  stage_id: string
  event_id: string
  rows: LeaderboardRow[]
  generated_at: string
}

export interface LeaderboardResponse {
  visible: boolean
  message?: string
  version?: number
  snapshot?: LeaderboardSnapshot | null
  generated_at?: string
}

export interface ResultEntry {
  component: string
  kind: string
  points: number
  reason_code: string
  title: string | null
  receipt_code: string | null
  matched_bug_code: string | null
  received_at: string | null
}

export interface ResultsResponse {
  released: boolean
  message?: string
  /** Team's rank among ranked teams; present once released (REM-049). */
  rank?: number | null
  /** Null while unreleased (pre-release payloads carry null totals). */
  total?: number | null
  by_component?: Record<string, number>
  penalties?: number
  entries?: ResultEntry[]
}

export interface ReviewQueueItem {
  review_item_id: string
  submission_id: string
  kind: SubmissionKind
  title: string
  file_path: string | null
  line_range: [number | null, number | null]
  category: string | null
  received_at: string
  priority: number
  status: 'open' | 'claimed' | 'decided'
  claimed_by_me: boolean
}

export interface ReviewDetail {
  review_item_id: string
  status: 'open' | 'claimed' | 'decided'
  /**
   * Spec 6.7 claim visibility for the release control: true when the
   * signed-in reviewer holds the live claim. The server computes it from
   * the token (the queue row carries the same flag), so the client never
   * decides claim ownership on its own.
   */
  claimed_by_me?: boolean
  submission: {
    id: string
    kind: SubmissionKind
    title: string
    payload: Record<string, unknown>
    file_path: string | null
    line_start: number | null
    line_end: number | null
    category: string | null
    received_at: string
    receipt_code: string
    flag_code: string | null
    status: string
  }
  file: { content: string; lang: string; line_count: number } | null
  team_total_reports: number
}

export interface AdminEvent {
  id: string
  slug: string
  name: string
  status: string
  starts_at: string | null
  ends_at: string | null
  timezone: string
  max_participants: number
  max_teams: number
  rules_version: number
  config_version: number
}

export interface LiveStage {
  id: string
  name: string
  status: StageStatus
  starts_at: string | null
  ends_at: string | null
  results_published_at: string | null
  config: Record<string, unknown>
}

export interface LiveOps {
  teams: number
  participants_online_estimate: number
  submission_counts: Record<string, number>
  job_queue: {
    oldest_queued_age_s: number
    dead_letters: number
    /** Latest dead-lettered jobs (verified in admin.py live ops); read-only surface. */
    dead_letter_jobs?: { id: string; kind: string; last_error: string; updated_at: string | null }[]
  }
  review_backlog: number
  // The /live stage rows carry kind and ordinal (see the admin query), so
  // the four-level operations section reads them from the same payload.
  stages: LiveStageRow[]
  health: { database_app: string; database_gt: string; clock: string | null }
  kill_switches: Record<string, boolean>
}

export interface ReadinessItem {
  key: string
  label: string
  state: 'checked' | 'unchecked' | 'na'
  owner: string | null
  checked_at: string | null
}

export interface AuditEntry {
  seq: number
  ts: string
  actor_role: string
  action: string
  entity_type: string
  entity_id: string | null
  request_id: string
  details: Record<string, unknown> | string | null
}

export interface AuditVerifyResult {
  scope: string
  scopes_checked: number
  entries: number
  verified: number
  broken_at: string | null
  broken_scope: string | null
  intact: boolean
}

export interface Dispute {
  id: string
  status: string
  statement: string
  created_at: string
  title: string
  receipt_code: string
  submission_id: string
}

export interface SystemHealth {
  databases: { app: string; gt: string }
  jobs: Record<string, number>
  oldest_queued_job_age_s: number
  profile: string
  environment: string
  runner_enabled: boolean
  ai_assessment_enabled: boolean
  feature_flags?: Record<string, boolean>
  /** Verified extras of GET /v1/admin/system/health (admin.py). */
  outbox?: { depth: number; oldest_undelivered_age_s: number }
  review_backlog?: number
  open_disputes?: number
}

/** REM-036: one row of GET /v1/ops/flags. */
export interface FeatureFlag {
  name: string
  description: string
  overlay_enabled: boolean | null
  ceiling_enabled: boolean
  effective_enabled: boolean
  reason: string | null
  changed_at: string | null
  ceiling_setting: string | null
}

export interface ExportFile {
  filename: string
  content: string
}

/* ---------------- AUD-004: four-level admin operations ---------------- */

/** Stage rows from GET /v1/admin/events/{id}/live carry kind and ordinal. */
export interface LiveStageRow extends LiveStage {
  kind: string
  ordinal: number
}

/** One row of GET /v1/admin/events/{id}/challenges: safe metadata, no ground-truth secrets. */
export interface ChallengeVersionRow {
  id: string
  slug: string
  title: string
  version: number
  status: string
  content_hash: string
  frozen_at: string | null
  published_at: string | null
  created_at: string
}

/** GET /v1/admin/events/{id}/progress: server pointer for one member. */
export interface AdminProgressPointer {
  level_no: number
  node: string
}

/** GET /v1/admin/events/{id}/progress: one member with per-level statuses. */
export interface AdminProgressMember {
  /** Stable key: display names can repeat within one team (round 3, nit 13). */
  user_id: string
  name: string
  pointer: AdminProgressPointer | null
  /** Level number as a string key ("1".."4") to a participant_progress status. */
  levels: Record<string, string>
}

/** GET /v1/admin/events/{id}/progress: one team with its repository lock. */
export interface AdminProgressTeam {
  team_id: string
  team_name: string
  repo_option: string | null
  lock_source: string | null
  members: AdminProgressMember[]
}

/** GET /v1/admin/events/{id}/progress response (team/member level matrix). */
export interface AdminProgressResponse {
  event_id: string
  teams: AdminProgressTeam[]
  level_count: number
}

export const CATEGORIES = [
  'logic',
  'input_validation',
  'authentication_authorization',
  'injection',
  'cryptography',
  'resource_handling',
  'concurrency',
  'error_handling',
  'configuration',
  'integration_api_contract',
  'data_handling',
  'other',
] as const

export const SEVERITIES: Severity[] = ['low', 'medium', 'high', 'critical']

export const DECISIONS = [
  'accept_full',
  'accept_partial',
  'duplicate',
  'reject_invalid',
  'unplanned_valid',
  'needs_second_review',
] as const

export const RUBRIC_KEYS = ['functionality', 'root_cause', 'code_quality', 'testing', 'evidence'] as const

/* ---------------- event-day operations: incidents, adjustments, rescore ---------------- */

/** GET /v1/admin/events/{id}/teams row (organizer read; admin_malpractice filter target). */
export interface AdminTeam {
  id: string
  name: string
  member_count: number
}

/** GET /v1/admin/malpractice/event-types row. */
export interface MalpracticeEventType {
  value: string
  label: string
}

export interface MalpracticeEventTypesResponse {
  types: MalpracticeEventType[]
}

export type IncidentStatus = 'new' | 'under_review' | 'confirmed' | 'dismissed' | 'action_taken'
export type IncidentSeverity = 'low' | 'medium' | 'high' | 'critical'
export const STATUSES: IncidentStatus[] = ['new', 'under_review', 'confirmed', 'dismissed', 'action_taken']

/** Summary row of GET /v1/admin/events/{id}/incidents (admin_malpractice.py _summary). */
export interface IncidentSummary {
  id: string
  eventId: string
  teamId: string
  teamName: string
  participantId: string | null
  participantName: string | null
  type: string
  timestamp: string
  roundId: string | null
  roundName: string | null
  severity: IncidentSeverity
  status: IncidentStatus
  warningIssued: boolean
  penaltyApplied: boolean
  details: Record<string, unknown> | null
}

export interface IncidentsResponse {
  incidents: IncidentSummary[]
  total: number
  limit: number
  offset: number
}

/** Event trail row of GET /v1/admin/incidents/{id}. */
export interface IncidentEvent {
  id: string
  timestamp: string
  kind: string
  detail: string
  actorId: string | null
}

/** Investigation note row of GET /v1/admin/incidents/{id}. */
export interface IncidentNote {
  id: string
  timestamp: string
  admin: string
  body: string
}

export interface IncidentDetail extends IncidentSummary {
  events: IncidentEvent[]
  notes: IncidentNote[]
}

/** PATCH /v1/admin/incidents/{id}/status response (organizer write, no reason field in contract). */
export interface IncidentStatusResponse {
  ok: boolean
  status: IncidentStatus
}

/** POST /v1/admin/incidents/{id}/penalty response (admin + step-up + confirm). */
export interface PenaltyResponse {
  ok: boolean
  penalty_points: number
  status: IncidentStatus
  snapshot_refresh_queued?: boolean
}

/** POST /v1/admin/adjustments response (admin + step-up). */
export interface AdjustmentResponse {
  ok: boolean
  snapshot_refresh_queued?: boolean
}

/** POST /v1/admin/submissions/{id}/rescore response (organizer/admin + step-up, 202). */
export interface RescoreResponse {
  ok: boolean
  submission_id: string
}

/** GET /v1/review/queue response (review.view: reviewer/organizer/admin monitor view). */
export interface ReviewQueueResponse {
  items: ReviewQueueItem[]
  next_cursor: string | null
  total: number
}
