export type Role = 'participant' | 'reviewer' | 'organizer' | 'admin'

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

export type LevelStatus = 'locked' | 'available' | 'in_progress' | 'submitted' | 'auto_submitted' | 'missed'
export type LevelNode = 'explain' | 'exec' | 'done'

export const ERROR_CATALOG: Record<string, [number, string]> = {
  AUTH_INVALID_CREDENTIALS: [401, 'Email or password is incorrect.'],
  AUTH_TOKEN_EXPIRED: [401, 'Your session expired. Please sign in again.'],
  AUTH_SESSION_REVOKED: [401, 'Your session ended. Please sign in again.'],
  AUTH_RATE_LIMITED: [429, 'Too many attempts. Try again shortly.'],
  AUTH_FORBIDDEN: [403, 'You do not have access to this.'],
  RULES_NOT_ACCEPTED: [403, 'Please accept the current rules to continue.'],
  ROUND_NOT_ACTIVE: [409, 'This round is not active.'],
  ROUND_PAUSED: [409, 'The round is paused. Your timer is stopped.'],
  ROUND_ENDED: [409, 'Time is up. This report was not accepted.'],
  PAYLOAD_TOO_LARGE: [413, 'The request body is too large.'],
  SUBMISSION_INVALID: [422, 'Some fields are invalid.'],
  SUBMISSION_CAP_REACHED: [429, 'You have reached the report limit for this file.'],
  SUBMISSION_COOLDOWN: [429, 'Please wait before another report on this file.'],
  IDEMPOTENCY_CONFLICT: [409, 'This request conflicts with an earlier one.'],
  DRAFT_VERSION_CONFLICT: [412, 'This draft was changed in another tab.'],
  RUN_RATE_LIMITED: [429, 'Please wait before running again.'],
  RUN_LANGUAGE_UNSUPPORTED: [422, 'This language is not available.'],
  RUNNER_UNAVAILABLE: [503, 'Running code is unavailable right now. You can still write and submit reports.'],
  FILE_NOT_FOUND: [404, 'File not found.'],
  PATH_INVALID: [400, 'Invalid path.'],
  KEY_NOT_AVAILABLE: [425, 'The round has not started.'],
  SERVICE_DEGRADED: [503, 'Service is busy. Your work is saved and will be sent automatically.'],
  ADMIN_STEP_UP_REQUIRED: [403, 'Confirm your identity to continue.'],
  GROUND_TRUTH_LOCKED: [409, 'This version is frozen. Create a revision.'],
  REPO_ALREADY_LOCKED: [409, 'Your team already locked a repository option. The choice is final.'],
  REPO_NOT_LOCKED: [409, 'Your team lead has not locked a repository yet.'],
  TEAM_FULL: [409, 'This team is already at the member limit.'],
  LEVEL_NOT_OPEN: [409, 'This level is not open yet.'],
  TEAM_GATE_BLOCKED: [409, 'Your team cannot enter this level yet. Some teammates are still working.'],
  LEVEL_ALREADY_SUBMITTED: [409, 'This level is already submitted and cannot be reopened.'],
  ARTIFACT_INVALID: [422, 'The uploaded artifact is invalid.'],
  ARTIFACT_REQUIRED: [422, 'This level needs an uploaded artifact or a computed diff.'],
  ARTIFACT_QUOTA_EXCEEDED: [429, 'Your team has reached its artifact storage limit.'],
  LOCATION_INVALID: [422, 'One of the file locations is invalid.'],
  FLAG_INVALID: [422, 'This flag was not accepted.'],
  FLAG_ALREADY_SUBMITTED: [409, 'Your team already submitted this flag.'],
  NOT_FOUND: [404, 'Not found.'],
  VALIDATION_ERROR: [422, 'Some fields are invalid.'],
  INTERNAL_ERROR: [500, 'Something went wrong.'],
  FINALIZE_BLOCKED: [409, 'Event cannot be finalized yet.'],
  RELEASE_BLOCKED: [409, 'Results cannot be released yet.'],
  REASON_REQUIRED: [422, 'A reason is required for this action.'],
  CLIENT_VERSION_UNSUPPORTED: [426, 'Your app version is no longer supported. Please refresh.'],
  RESCORE_NOT_AVAILABLE: [409, 'Rescore is not available for this submission.'],
  AUDIT_CHAIN_BROKEN: [409, 'Audit chain verification failed.'],
  HIDDEN_TESTS_UNAVAILABLE: [501, 'Hidden functional tests are not available: the runner is not configured.'],
  FEATURE_FLAG_INVALID: [422, 'Unknown or locked feature flag.'],
  SUBMISSIONS_DISABLED: [503, 'Submissions are temporarily disabled by the operators.'],
  DISPUTES_DISABLED: [503, 'Disputes are temporarily disabled by the operators.'],
  REVISION_CONFLICT: [409, 'Your base revision is out of date. Choose take-server or overwrite.'],
  WORKSPACE_LEASE_EXPIRED: [401, 'Your workspace lease expired. Reauthorize to continue.'],
  WORKSPACE_NOT_OPEN: [409, 'This workspace is closed; the level was fenced.'],
  WORKSPACE_QUOTA_EXCEEDED: [429, 'Workspace limit reached. Your work is saved locally; retry shortly.'],
  WORKSPACE_BACKPRESSURE: [429, 'Server is busy. Your work is saved locally; retry shortly.'],
  WORKSPACE_NOT_READY: [409, 'This level is not open yet; its base artifact is not frozen.'],
  EXECUTION_DISABLED: [503, 'Remote execution is unavailable right now. Your work is saved.'],
  EXECUTION_QUEUE_FULL: [429, 'The execution queue is full. Please try again shortly.'],
  EXECUTION_ALREADY_QUEUED: [429, 'You already have a command queued or running.'],
  COMMAND_NOT_ALLOWED: [422, 'This command is not in the approved list for this challenge.'],
}

export interface UserRecord {
  id: string
  tenantId: string
  email: string
  name: string
  role: Role
  passwordSalt: string
  passwordHash: string
  passwordSet: boolean
  tokenVersion: number
  createdAt: string
}

export interface SessionRecord {
  id: string
  userId: string
  refreshToken: string
  createdAt: string
  lastSeenAt: string
  device: string
  revokedAt: string | null
  stepUpExpiresAt: number | null
}

export interface TeamRecord {
  id: string
  eventId: string
  name: string
  joinCode: string
  members: Array<{ userId: string; isLead: boolean; joinedAt: string }>
  repoChoice: {
    optionKey: string
    challengeVersionId: string
    lockedAt: string
    lockSource: 'lead' | 'admin_override'
    idempotencyKey: string
    lockedByUserId: string
    lockedByName: string
  } | null
}

export interface EventRecord {
  id: string
  tenantId: string
  slug: string
  name: string
  status: string
  startsAt: string | null
  endsAt: string | null
  timezone: string
  durationMinutes: number
  maxParticipants: number
  maxTeams: number
  rulesVersion: number
  configVersion: number
  config: Record<string, any>
  createdAt: string
}

export interface ConfigRevisionRecord {
  version: number
  config: Record<string, any>
  ruleSetHash: string
  reason: string
  createdAt: string
  frozenAt: string | null
}

export interface StageRecord {
  id: string
  eventId: string
  name: string
  kind: 'main' | 'practice' | 'bonus' | 'level'
  ordinal: number
  status: StageStatus
  startsAt: string | null
  endsAt: string | null
  graceSeconds: number
  resultsPublishedAt: string | null
  config: Record<string, any>
  ruleSetHash: string
  createdAt: string
}

export interface ChallengeFileEntry {
  path: string
  lang: string
  content: string
  sha256: string
  sizeBytes: number
  lineCount: number
}

export interface ChallengeVersionRecord {
  id: string
  eventId: string
  slug: string
  title: string
  version: number
  status: 'draft' | 'frozen' | 'published'
  instructionsMd: string
  contentHash: string
  frozenAt: string | null
  publishedAt: string | null
  createdAt: string
  files: Map<string, ChallengeFileEntry>
}

export interface RepoOptionRecord {
  id: string
  eventId: string
  optionKey: string
  label: string
  description: string
  challengeVersionId: string
}

export interface GtBugRecord {
  id: string
  challengeVersionId: string
  code: string
  ticket: string | null
  level: number | null
  title: string
  severity: 'low' | 'medium' | 'high' | 'critical'
  category: string
  points: number
  rootCauseGroup: string
  explanation: string
  fixGuidance: string | null
  aliases: Array<[string, number]>
  locations: Array<{ filePath: string; lineStart: number; lineEnd: number; primary: boolean }>
}

export interface GtFlagRecord {
  id: string
  challengeVersionId: string
  flagKey: string
  plaintext: string
  points: number
  maxAwards: number
  positionLabel: string
}

export interface ParticipantProgressRecord {
  userId: string
  eventId: string
  pointerLevel: number
  pointerNode: LevelNode
  levels: Record<number, { status: LevelStatus; submissionId: string | null; submittedAt: string | null }>
}

export interface SubmissionRecord {
  id: string
  eventId: string
  stageId: string
  challengeVersionId: string | null
  teamId: string
  authorId: string
  levelNo: number | null
  kind: 'bug_report' | 'ctf_flag' | 'level_artifact'
  title: string
  filePath: string | null
  lineStart: number | null
  lineEnd: number | null
  category: string | null
  flagCode: string | null
  receiptCode: string
  receivedAt: string
  status: string
  matchedBugCode: string | null
  points: number | null
  payload: Record<string, any>
  idempotencyKey: string | null
}

export interface ReviewItemRecord {
  id: string
  submissionId: string
  eventId: string
  stageId: string
  teamId: string
  priority: number
  status: 'open' | 'claimed' | 'decided'
  claimedBy: string | null
  claimedAt: string | null
  decision: string | null
  awardedPoints: number | null
  notes: string | null
}

export interface LedgerEntryRecord {
  id: string
  eventId: string
  stageId: string
  teamId: string
  submissionId: string | null
  component: string
  kind: 'award' | 'penalty' | 'adjustment' | 'bonus'
  points: number
  reasonCode: string
  createdAt: string
}

export interface AnnouncementRecord {
  id: string
  eventId: string
  severity: 'info' | 'warning' | 'critical'
  audience: 'all' | 'participants' | 'staff'
  body: string
  author: string
  createdAt: string
}

export interface ReadinessItemRecord {
  key: string
  label: string
  state: 'checked' | 'unchecked' | 'na'
  owner: string | null
  checkedAt: string | null
}

export interface AuditEntryRecord {
  seq: number
  ts: string
  actorId: string | null
  actorRole: string
  action: string
  entityType: string
  entityId: string | null
  requestId: string
  details: Record<string, any> | null
  prevHash: string
  entryHash: string
}

export interface DisputeRecord {
  id: string
  eventId: string
  submissionId: string
  teamId: string
  status: 'open' | 'resolved' | 'rejected'
  statement: string
  resolution: string | null
  createdAt: string
  title: string
  receiptCode: string
}

export type IncidentStatus = 'new' | 'under_review' | 'confirmed' | 'dismissed' | 'action_taken'

export interface IncidentRecord {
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
  severity: 'low' | 'medium' | 'high' | 'critical'
  status: IncidentStatus
  warningIssued: boolean
  penaltyApplied: boolean
  details: Record<string, any> | null
  events: Array<{ id: string; timestamp: string; kind: string; detail: string; actorId: string | null }>
  notes: Array<{ id: string; timestamp: string; admin: string; body: string }>
}

export interface FeatureFlagRecord {
  name: string
  description: string
  overlayEnabled: boolean | null
  ceilingEnabled: boolean
  effectiveEnabled: boolean
  reason: string | null
  changedAt: string | null
  ceilingSetting: string | null
}

export interface ArtifactRecord {
  id: string
  teamId: string
  authorId: string
  levelNo: number
  kind: 'zip' | 'diff' | 'patch'
  filename: string
  sha256: string
  sizeBytes: number
  entryCount: number | null
  status: string
  content: Buffer
  createdAt: string
}

export interface WorkspaceRecord {
  workspaceId: string
  eventId: string
  teamId: string
  levelNo: number
  status: 'open' | 'frozen'
  revision: number
  snapshotRevision: number
  writeEpoch: number
  authVersion: number
  stateHash: string
  files: Record<string, { content: string; mode: string }>
  deadline: string | null
  baseCommit: string
  revisions: Array<{ revision: number; stateHash: string; committedAt: string; clientChangeId: string }>
  receipts: Map<string, { client_change_id: string; workspace_id: string; revision: number; change_hash: string; committed_at: string; replay: boolean }>
}
