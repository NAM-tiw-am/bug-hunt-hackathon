// Workspace sync + bounded command runner API client (v3.6 component 3).
//
// CONTRACT NOTE FOR THE BACKEND AGENT — every endpoint this module calls, in
// the exact shape the frontend codes against (section numbers from v3.6.md):
//
//   PATCH /v1/workspaces/{workspace_id}/changes          (6.3)
//     body: { client_change_id: string(uuid), base_revision: number,
//             change_bytes: number, change_hash: string(sha256 hex),
//             files: Record<path, content> }   // the COMPLETE file map
//     change_bytes = sum of per-file UTF-8 byte lengths;
//     change_hash  = sha256 over JSON.stringify({ files: <sorted key map> }).
//     200 -> durable receipt { client_change_id, workspace_id, revision,
//                              change_hash, committed_at }
//     409 REVISION_CONFLICT -> error envelope with
//       error.details = { revision, state_hash, files }  (server full doc)
//     IDEMPOTENCY_CONFLICT / quota codes arrive as the standard envelope.
//
//   GET /v1/workspaces/{workspace_id}/document           (6.3 step 11, 6.4)
//     200 -> { workspace_id, revision, state_hash, files }
//
//   GET /v1/workspaces/{workspace_id}/commands           (10.0)
//     200 -> { workspace_id, commands: [{ id, label, argv }] }   // allowlist
//
//   POST /v1/workspaces/{workspace_id}/commands/{command_id}/run   (10.0)
//     200 -> { job_id, status, queue_position }   // status: queued|running
//     429 -> backpressure (Retry-After honored)
//
//   GET /v1/workspaces/{workspace_id}/commands/jobs/{job_id}       (10.1/10.5)
//     200 -> { job_id, status: queued|running|completed|cancelled|failed,
//              queue_position: number|null, degraded: boolean,
//              output: string, output_format: 'text'|'markdown',
//              truncated: boolean, exit_code: number|null, error: string|null }
//
//   WSS /v1/workspaces/{workspace_id}/notifications/ws   (6.6, one per
//     participant) -> frames { workspace_id, revision, state_hash } only.
//
//   The level workspace payload (GET /v1/levels/{n}/workspace) gains optional
//   v3.6 fields: workspace_id: string, revision: number, state_hash: string,
//   lease: { write_epoch, auth_version, expires_at } | null,
//   allowed_commands: [{ id, label, argv }] | undefined, frozen: boolean.
//
// Until the backend ships these, callers treat every failure as "local only,
// not server-saved" (6.4) — the UI degrades honestly instead of faking state.

import { api, ApiRequestError } from './api'
import type { FileMap, ChangeReceipt, ServerDocument } from './workspace-sync/autosave'

export interface LeaseState {
  write_epoch: number
  auth_version: number | string
  expires_at: string
}

/** Server-owned v3.6 workspace state; all fields optional until backend ships. */
export interface WorkspaceV36State {
  workspace_id: string
  revision: number
  state_hash: string
  files: FileMap
  lease: LeaseState | null
  frozen: boolean
}

export interface WorkspaceCommandSpec {
  id: string
  label: string
  /** Preview argv for honesty; the server validates allowlist membership. */
  argv: string[]
}

export type CommandJobStatus = 'queued' | 'running' | 'completed' | 'cancelled' | 'failed'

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
  serverDocument?: ServerDocument
  retryAfterMs?: number
  message?: string
} {
  if (err instanceof ApiRequestError) {
    if (err.network) return { kind: 'network', message: err.serverMessage }
    if (err.code === 'REVISION_CONFLICT') {
      const details = err.details ?? {}
      const files = (details['files'] as FileMap | undefined) ?? {}
      return {
        kind: 'conflict',
        serverDocument: {
          workspace_id: (details['workspace_id'] as string | undefined) ?? '',
          revision: typeof details['revision'] === 'number' ? (details['revision'] as number) : 0,
          state_hash: typeof details['state_hash'] === 'string' ? (details['state_hash'] as string) : '',
          files,
        },
        message: err.serverMessage,
      }
    }
    if (err.code === 'IDEMPOTENCY_CONFLICT') return { kind: 'idempotency', message: err.serverMessage }
    if (err.code.includes('QUOTA') || err.code === 'TOO_LARGE' || err.status === 413 || err.status === 429) {
      return { kind: 'quota', retryAfterMs: 1500, message: err.serverMessage }
    }
    return { kind: 'rejected', message: err.serverMessage }
  }
  return { kind: 'network', message: err instanceof Error ? err.message : 'unknown send failure' }
}

/** PATCH /workspaces/{id}/changes — the 6.3 write protocol, client side. */
export async function patchWorkspaceChanges(workspaceId: string, body: {
  client_change_id: string
  base_revision: number
  change_bytes: number
  change_hash: string
  files: FileMap
}): Promise<ChangeReceipt> {
  return api<ChangeReceipt>(`/v1/workspaces/${encodeURIComponent(workspaceId)}/changes`, {
    method: 'PATCH',
    body,
  })
}

/** GET /workspaces/{id}/document — server full document for conflict/outage recovery. */
export function fetchWorkspaceDocument(workspaceId: string): Promise<WorkspaceV36State> {
  return api<WorkspaceV36State>(`/v1/workspaces/${encodeURIComponent(workspaceId)}/document`)
}

/** GET /workspaces/{id}/commands — the per-challenge allowlist (10.0). */
export function fetchWorkspaceCommands(workspaceId: string): Promise<{ workspace_id: string; commands: WorkspaceCommandSpec[] }> {
  return api<{ workspace_id: string; commands: WorkspaceCommandSpec[] }>(
    `/v1/workspaces/${encodeURIComponent(workspaceId)}/commands`,
  )
}

/** POST /workspaces/{id}/commands/{command_id}/run — one bounded job. */
export function dispatchWorkspaceCommand(workspaceId: string, commandId: string): Promise<{ job_id: string; status: CommandJobStatus; queue_position: number | null }> {
  return api<{ job_id: string; status: CommandJobStatus; queue_position: number | null }>(
    `/v1/workspaces/${encodeURIComponent(workspaceId)}/commands/${encodeURIComponent(commandId)}/run`,
    { method: 'POST' },
  )
}

/** GET /workspaces/{id}/commands/jobs/{job_id} — capped status + output. */
export function fetchCommandJob(workspaceId: string, jobId: string): Promise<CommandJob> {
  return api<CommandJob>(
    `/v1/workspaces/${encodeURIComponent(workspaceId)}/commands/jobs/${encodeURIComponent(jobId)}`,
  )
}
