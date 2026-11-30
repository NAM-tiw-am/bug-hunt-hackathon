// WSS notification client logic (v3.6 sections 6.3 step 8-9 and 6.6).
//
// One notification socket per participant. A frame carries ONLY
// workspace_id / revision / state_hash — never content. The client NEVER
// trusts a frame as content: on notification it fetches the current snapshot
// plus revisions above its last applied revision. If the socket fails, a
// bounded poller keeps the same refresh behavior on an interval.

export interface NotificationFrame {
  workspace_id: string
  revision: number
  state_hash: string
}

/**
 * Build the notification WebSocket URL from the current HTTP origin.
 * Shipped backend contract (routers/workspace.py): WS
 * /v1/workspaces/{id}/notify?token=<lease token> — the workspace lease
 * authenticates the socket (signature + epoch re-checked at connect).
 */
export function workspaceNotificationWsUrl(origin: string, workspaceId: string, leaseToken: string): string {
  const wsOrigin = origin.replace(/^http:/, 'ws:').replace(/^https:/, 'wss:')
  const token = encodeURIComponent(leaseToken)
  return `${wsOrigin}/v1/workspaces/${encodeURIComponent(workspaceId)}/notify?token=${token}`
}

/**
 * Strict frame parser. A frame is trusted only for the (workspace_id,
 * revision, state_hash) triple; any additional keys are ignored, and any
 * frame missing or mis-typing those keys is dropped (never surfaced as
 * content). This is the "notification is never the sole copy of content"
 * guarantee at the parse boundary.
 */
export function parseNotificationFrame(raw: unknown): NotificationFrame | null {
  if (raw === null || typeof raw !== 'object' || Array.isArray(raw)) return null
  const record = raw as Record<string, unknown>
  const workspaceId = record['workspace_id']
  const revision = record['revision']
  const stateHash = record['state_hash']
  if (typeof workspaceId !== 'string' || workspaceId.length === 0) return null
  if (typeof revision !== 'number' || !Number.isInteger(revision) || revision < 0) return null
  if (typeof stateHash !== 'string') return null
  return { workspace_id: workspaceId, revision, state_hash: stateHash }
}

/**
 * True when a frame should trigger a snapshot fetch for the given local
 * revision: any revision strictly greater than local, or a same-revision
 * hash mismatch (convergence check per 6.3 step 9).
 */
export function frameRequiresFetch(frame: NotificationFrame, localRevision: number, localHash: string | null): boolean {
  if (frame.revision > localRevision) return true
  return frame.revision === localRevision && localHash !== null && frame.state_hash !== localHash
}

/* ---------- reconnect backoff ---------- */

export const WS_BACKOFF_BASE_MS = 1000
export const WS_BACKOFF_CAP_MS = 30000
/** Up to 40 percent additive jitter, per the jittered-backoff requirement. */
export const WS_BACKOFF_JITTER_FACTOR = 0.4

/**
 * Jittered exponential backoff. `rand` is injected so tests are deterministic
 * (Math.random in production). Attempt 1 -> base, attempt n -> base * 2^(n-1),
 * multiplied by (1 + rand * jitter), then capped — the cap bounds the FINAL
 * delay, so jitter cannot push a saturated attempt past the envelope.
 */
export function nextBackoffMs(attempt: number, rand: number, baseMs = WS_BACKOFF_BASE_MS, capMs = WS_BACKOFF_CAP_MS): number {
  const safeAttempt = Math.max(1, Math.floor(attempt))
  const clampedRand = Math.min(1, Math.max(0, rand))
  const exponential = baseMs * Math.pow(2, safeAttempt - 1)
  const jittered = exponential * (1 + clampedRand * WS_BACKOFF_JITTER_FACTOR)
  return Math.round(Math.min(capMs, jittered))
}

/* ---------- polling fallback ---------- */

export const WS_POLL_INTERVAL_MS = 10000
/** After this many consecutive failures the client degrades to polling. */
export const WS_FALLBACK_AFTER_FAILURES = 3

export type WsTransportState = 'connecting' | 'open' | 'reconnecting' | 'polling' | 'closed'

/**
 * Pure fallback policy: consecutive socket failures at or above
 * WS_FALLBACK_AFTER_FAILURES degrade to polling; a later open() promotes the
 * socket back and stops the poller.
 */
export function nextTransportState(
  current: WsTransportState,
  event: 'open' | 'error' | 'close' | 'poll-start' | 'poll-stop' | 'shutdown',
): WsTransportState {
  switch (event) {
    case 'open':
      return 'open'
    case 'error':
      if (current === 'polling') return 'polling'
      if (current === 'reconnecting') return 'reconnecting'
      return 'connecting'
    case 'close':
      if (current === 'polling') return 'polling'
      return 'reconnecting'
    case 'poll-start':
      return 'polling'
    case 'poll-stop':
      return 'reconnecting'
    case 'shutdown':
      return 'closed'
    default:
      return current
  }
}

/** True when the poller should fire now (not before the next interval). */
export function pollDue(nowMs: number, lastPollMs: number | null, intervalMs = WS_POLL_INTERVAL_MS): boolean {
  if (lastPollMs === null) return true
  return nowMs - lastPollMs >= intervalMs
}

/**
 * Reconcile decision after a snapshot fetch: whether the local document
 * converged to the server state hash (6.3 step 9 shows convergence).
 */
export function convergedToServer(localHash: string | null, serverHash: string): boolean {
  return localHash !== null && localHash === serverHash
}
