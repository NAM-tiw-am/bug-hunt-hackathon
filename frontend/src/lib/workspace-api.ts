// Workspace sync + bounded command runner API client (v3.6 component 3).
//
// SHIPPED BACKEND CONTRACT (verified against backend/app/workspace.py,
// routers/workspace.py and routers/execution.py, the source of truth):
//
//   PATCH /v1/workspaces/{workspace_id}/changes          (§6.3)
//     header: X-Workspace-Lease: <lease token>
//     body: { client_change_id: string(uuid), base_revision: number,
//             change_bytes: string, change_hash: string(sha256 hex),
//             recovery?: boolean }
//     change_bytes = the canonical FULL-DOCUMENT string produced by
//       workspace.encode_document: json.dumps({"files": files}, sort_keys=True,
//       separators=(",", ":"), ensure_ascii=False) with entries
//       {content, mode:"100644"}; the client mirrors this exactly via
//       serializeFileMap() in ./workspace-sync/autosave.
//     change_hash = SHA-256 hex over EXACTLY those bytes (the server re-computes
//       sha256(change_bytes) and rejects any mismatch, and additionally rejects
//       non-canonically-encoded documents).
//     200 -> durable receipt { client_change_id, workspace_id, revision,
//                              change_hash, committed_at, replay }
//     409 REVISION_CONFLICT -> error envelope with
//       error.details = { current_revision, state_hash, document }  (server files)
//     409 IDEMPOTENCY_CONFLICT / quota + backpressure codes arrive as the
//       standard envelope (WORKSPACE_BACKPRESSURE details carry retry_after_s).
//     401 WORKSPACE_LEASE_EXPIRED -> reauthorization required (re-issue lease).
//
//   GET /v1/workspaces/{workspace_id}/document           (§6.3 step 11, §6.4)
//     200 -> { workspace_id, revision, state_hash, files, manifest }
//
//   Execution practice surfaces (§10, routers/execution.py + execution/practice.py):
//     POST /v1/execution/sessions                 {workspace_id, level_no}
//         -> {session_id, admitted, level_no}     (ONE command context per team)
//     POST /v1/execution/sessions/lease           {session_id}
//         -> {lease_token, ttl_s}                 (300 s session lease)
//     GET  /v1/execution/challenges/{challenge_version_id}/commands
//         -> {commands:[{command_id, command_key, display_name,
//                       command_template, toolchain_profile_id, cwd, enabled}]}
//     POST /v1/execution/practice  {session_id, challenge_version_id,
//                                   command_key, lease_token}
//         202 -> {job_id, status: "queued", command_key}
//     GET  /v1/execution/practice/{job_id}
//         -> {job_id, status, exit_code, output, output_truncated}
//        status is already the participant vocabulary (queued | running |
//        completed | cancelled | failed; accepted->completed and timed_out /
//        non-zero exit -> failed are mapped server-side in execution/practice.py).
//     POST /v1/execution/practice/{job_id}/cancel -> {job_id, cancelled, reason}
//
//   WSS notifications: WS /v1/workspaces/{id}/notify?token=<lease token>.

import { api, ApiRequestError } from './api'
import type { FileMap, ChangeReceipt, ServerDocument } from './workspace-sync/autosave'

/* ---------- workspace lease token store ---------- */

let activeWorkspaceLease: string | null = null

/**
 * The page (or auth layer) installs the CURRENT workspace lease token here as
 * soon as POST /v1/workspaces/lease (or lease/renew) returns it; every autosave
 * PATCH and the notification socket read it from here. A null/empty token makes
 * the server reject writes with WORKSPACE_LEASE_EXPIRED (honest failure).
 */
export function setActiveWorkspaceLease(token: string | null): void {
  activeWorkspaceLease = token
  if (token === null) activeWorkspaceLeaseRecord = null
}

export function getActiveWorkspaceLease(): string | null {
  return activeWorkspaceLease
}

/* ---------- workspace lease client (v3.6 section 6.2, shipped contract) ---------- */

/**
 * POST /v1/workspaces/lease and /v1/workspaces/{id}/lease/renew response
 * (workspace.py issue_workspace_lease / renew_workspace_lease): the signed
 * lease dict merged with document_summary and the workspace identity.
 */
export interface WorkspaceLease {
  lease_token: string
  /** ISO instant the lease expires (server clock). */
  lease_expires_at: string
  write_epoch: number
  auth_version: number
  write_until: string | null
  status: string
  level_no: number
  /** document_summary: durable revision + hash + snapshot revision. */
  revision: number
  state_hash: string
  snapshot_revision: number
  workspace_id: string
}

/** GET /v1/workspaces entry (routers/workspace.py my_workspaces). */
export interface WorkspaceDescriptor {
  workspace_id: string
  level_no: number
  status: string
  revision: number
  snapshot_revision: number
  write_epoch: number
  auth_version: number
  deadline: string | null
  base_commit: string | null
}

/** The full lease record behind the active token (null when cleared). */
let activeWorkspaceLeaseRecord: WorkspaceLease | null = null

/**
 * Install the FULL lease record returned by POST /v1/workspaces/lease (or
 * /lease/renew): the token feeds the X-Workspace-Lease header and the notify
 * socket, and the record's workspace_id/revision/state_hash are the sync
 * descriptor source (the levels workspace response never carries them).
 */
export function storeActiveWorkspaceLease(lease: WorkspaceLease): void {
  activeWorkspaceLeaseRecord = lease
  activeWorkspaceLease = lease.lease_token
}

/** The full active lease record, or null when no lease is installed. */
export function getActiveWorkspaceLeaseRecord(): WorkspaceLease | null {
  return activeWorkspaceLeaseRecord
}

export interface LeaseState {
  write_epoch: number
  auth_version: number | string
  expires_at: string
}

/**
 * Server-owned v3.6 workspace document state (GET /v1/workspaces/{id}/document
 * and the REVISION_CONFLICT recovery payload).
 */
export interface WorkspaceV36State {
  workspace_id: string
  revision: number
  state_hash: string
  files: Record<string, unknown>
  lease: LeaseState | null
  frozen: boolean
}

/** GET /v1/workspaces: this team's workspace descriptors (bearer auth). */
export function fetchWorkspaces(): Promise<{ workspaces: WorkspaceDescriptor[] }> {
  return api<{ workspaces: WorkspaceDescriptor[] }>('/v1/workspaces')
}

/** POST /v1/workspaces/lease {level_no}: issue (or re-issue) the write lease. */
export function issueWorkspaceLease(levelNo: number): Promise<WorkspaceLease> {
  return api<WorkspaceLease>('/v1/workspaces/lease', { method: 'POST', body: { level_no: levelNo } })
}

/** POST /v1/workspaces/{id}/lease/renew {lease_token}: refresh the same lease. */
export function renewWorkspaceLease(workspaceId: string, leaseToken: string): Promise<WorkspaceLease> {
  return api<WorkspaceLease>(`/v1/workspaces/${encodeURIComponent(workspaceId)}/lease/renew`, {
    method: 'POST',
    body: { lease_token: leaseToken },
  })
}

/**
 * The server document/allowlist payloads carry entries as objects
 * ({content, mode}); the editor works with path -> content strings. Narrow at
 * the API boundary so the rest of the client never sees server shapes.
 */
export function serverFilesToFileMap(files: Record<string, unknown> | undefined | null): FileMap {
  const out: FileMap = {}
  if (!files || typeof files !== 'object') return out
  for (const [path, entry] of Object.entries(files)) {
    if (typeof entry === 'string') out[path] = entry
    else if (entry !== null && typeof entry === 'object' && typeof (entry as { content?: unknown }).content === 'string') {
      out[path] = (entry as { content: string }).content
    }
  }
  return out
}

export interface WorkspaceCommandSpec {
  /* legacy page-provided allowlist entries */
  id?: string
  label?: string
  argv?: string[]
  /* shipped /v1/execution allowlist entries */
  command_key?: string
  display_name?: string
  command_template?: string
  toolchain_profile_id?: string | null
  cwd?: string
  enabled?: boolean
}

/** Allowlist identity: shipped key first, legacy id as fallback. */
export function commandKeyOf(spec: WorkspaceCommandSpec): string {
  return spec.command_key ?? spec.id ?? ''
}

export function commandLabelOf(spec: WorkspaceCommandSpec): string {
  return spec.display_name ?? spec.label ?? commandKeyOf(spec)
}

/** Preview of the exact command line the server will run (honesty, §10.0). */
export function commandPreviewOf(spec: WorkspaceCommandSpec): string {
  if (spec.command_template) return spec.command_template
  return (spec.argv ?? []).join(' ')
}

export type CommandJobStatus = 'queued' | 'running' | 'completed' | 'cancelled' | 'failed'

const PARTICIPANT_JOB_STATUSES: readonly CommandJobStatus[] = ['queued', 'running', 'completed', 'cancelled', 'failed']

/** The five-status participant vocabulary; anything unknown maps to failed. */
export function mapParticipantJobStatus(status: string): CommandJobStatus {
  return (PARTICIPANT_JOB_STATUSES as readonly string[]).includes(status) ? (status as CommandJobStatus) : 'failed'
}

export interface CommandJob {
  job_id: string
  status: CommandJobStatus
  queue_position: number | null
  degraded: boolean
  output: string
  output_format: 'text' | 'markdown'
  truncated: boolean
  exit_code: number | null
  error: string | null
}

/** Map an API failure into the engine's SendOutcome taxonomy. */
export function classifyChangeError(err: unknown): {
  kind: 'network' | 'conflict' | 'idempotency' | 'quota' | 'rejected'
  /** Server error envelope code when the failure came from an HTTP response. */
  code?: string
  serverDocument?: ServerDocument
  retryAfterMs?: number
  message?: string
} {
  if (err instanceof ApiRequestError) {
    if (err.network) return { kind: 'network', code: err.code, message: err.serverMessage }
    if (err.code === 'REVISION_CONFLICT') {
      // Shipped detail keys (workspace.accept_change):
      // { current_revision, state_hash, document }; document is the server
      // full file map ({path: {content, mode}}); narrowed below.
      const details = err.details ?? {}
      const revision = typeof details['current_revision'] === 'number' ? (details['current_revision'] as number) : 0
      const files = serverFilesToFileMap(details['document'] as Record<string, unknown>)
      return {
        kind: 'conflict',
        serverDocument: {
          workspace_id: '',
          revision,
          state_hash: typeof details['state_hash'] === 'string' ? (details['state_hash'] as string) : '',
          files,
        },
        message: err.serverMessage,
      }
    }
    if (err.code === 'IDEMPOTENCY_CONFLICT') return { kind: 'idempotency', code: err.code, message: err.serverMessage }
    if (err.code === 'WORKSPACE_LEASE_EXPIRED' || err.code === 'AUTH_FORBIDDEN') {
      return { kind: 'rejected', code: err.code, message: err.serverMessage || 'workspace lease expired; reauthorize' }
    }
    if (err.code === 'WORKSPACE_BACKPRESSURE' || err.code === 'WORKSPACE_QUOTA_EXCEEDED') {
      const raw = (err.details ?? {})['retry_after_s']
      const retryAfterMs = typeof raw === 'number' && Number.isFinite(raw) ? raw * 1000 : 1500
      return { kind: 'quota', code: err.code, retryAfterMs, message: err.serverMessage }
    }
    if (err.code.includes('QUOTA') || err.code === 'TOO_LARGE' || err.status === 413 || err.status === 429) {
      return { kind: 'quota', code: err.code, retryAfterMs: 1500, message: err.serverMessage }
    }
    // Stable 4xx rejections (LEVEL_ALREADY_SUBMITTED, PATH_INVALID,
    // VALIDATION_ERROR, ...): retrying the same body cannot help, so the
    // engine parks these instead of hot-retrying.
    return { kind: 'rejected', code: err.code, message: err.serverMessage }
  }
  return { kind: 'network', message: err instanceof Error ? err.message : 'unknown send failure' }
}

export interface PatchChangesBody {
  client_change_id: string
  base_revision: number
  /** Canonical full-document string (see serializeFileMap). */
  change_bytes: string
  /** SHA-256 hex over exactly the change_bytes bytes. */
  change_hash: string
  recovery?: boolean
}

/** PATCH /workspaces/{id}/changes: the §6.3 write protocol, client side. */
export async function patchWorkspaceChanges(workspaceId: string, body: PatchChangesBody, leaseToken?: string): Promise<ChangeReceipt> {
  const token = leaseToken ?? getActiveWorkspaceLease() ?? ''
  return api<ChangeReceipt>(`/v1/workspaces/${encodeURIComponent(workspaceId)}/changes`, {
    method: 'PATCH',
    body,
    headers: { 'X-Workspace-Lease': token },
  })
}

/** GET /workspaces/{id}/document: server full document for conflict/outage recovery. */
export async function fetchWorkspaceDocument(workspaceId: string): Promise<WorkspaceV36State> {
  const doc = await api<WorkspaceV36State>(`/v1/workspaces/${encodeURIComponent(workspaceId)}/document`)
  return { ...doc, files: serverFilesToFileMap(doc.files) as unknown as Record<string, unknown> }
}

/* ---------- shipped /v1/execution practice surfaces (§10) ---------- */

export interface ExecutionSession {
  session_id: string
  admitted: boolean
  level_no: number
}

/** POST /v1/execution/sessions: admit the ONE bounded command context. */
export function admitExecutionSession(workspaceId: string, levelNo: number): Promise<ExecutionSession> {
  return api<ExecutionSession>('/v1/execution/sessions', {
    method: 'POST',
    body: { workspace_id: workspaceId, level_no: levelNo },
  })
}

/** POST /v1/execution/sessions/lease: 300 s session lease. */
export function issueSessionLease(sessionId: string): Promise<{ lease_token: string; ttl_s: number }> {
  return api<{ lease_token: string; ttl_s: number }>('/v1/execution/sessions/lease', {
    method: 'POST',
    body: { session_id: sessionId },
  })
}

/** GET /v1/execution/challenges/{challenge_version_id}/commands: the allowlist. */
export function fetchWorkspaceCommands(challengeVersionId: string): Promise<{ commands: WorkspaceCommandSpec[] }> {
  return api<{ commands: WorkspaceCommandSpec[] }>(
    `/v1/execution/challenges/${encodeURIComponent(challengeVersionId)}/commands`,
  )
}

export interface PracticeDispatch {
  job_id: string
  status: CommandJobStatus
  command_key: string
}

/** POST /v1/execution/practice: dispatch ONE bounded pre-defined command (202). */
export function dispatchPracticeCommand(body: {
  session_id: string
  challenge_version_id: string
  command_key: string
  lease_token: string
}): Promise<PracticeDispatch> {
  return api<PracticeDispatch>('/v1/execution/practice', { method: 'POST', body })
}

export interface PracticeJobStatus {
  job_id: string
  status: CommandJobStatus
  exit_code: number | null
  output: string
  output_truncated: boolean
}

/** GET /v1/execution/practice/{job_id}: capped status + output. */
export function fetchPracticeJob(jobId: string): Promise<PracticeJobStatus> {
  return api<PracticeJobStatus>(`/v1/execution/practice/${encodeURIComponent(jobId)}`)
}

/** POST /v1/execution/practice/{job_id}/cancel: §10.4 cancellation. */
export function cancelPracticeJob(jobId: string): Promise<{ job_id: string; cancelled: boolean; reason?: string }> {
  return api<{ job_id: string; cancelled: boolean; reason?: string }>(
    `/v1/execution/practice/${encodeURIComponent(jobId)}/cancel`,
    { method: 'POST' },
  )
}
