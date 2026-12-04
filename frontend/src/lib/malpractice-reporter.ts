// Best-effort participant malpractice telemetry (POST /v1/malpractice/events).
//
// Client rules (gaps spec):
// - fire-and-forget: never awaited, never blocks the UI, never logs anywhere;
//   every failure is swallowed.
// - client-side coalesce window per type (~5s) so a burst of blocked events
//   does not spam the endpoint; the server coalesces same-type events per
//   participant within 10 minutes into one incident anyway.
// - the local bucket mirrors the server rate limit (30 events per minute);
//   once the bucket is full, further events are dropped until the window
//   resets.
// - on HTTP 429 the reporter backs off silently for 60 seconds.
// - occurred_at is never sent: participant clocks are untrusted and the
//   server records its own time.
// - repeated_suspicious_activity is never synthesized: the server escalates
//   severity itself on the third telemetry event inside one incident. This is
//   enforced at runtime by the MALPRACTICE_EVENT_TYPES allow-list in report(),
//   not only by the compile-time union, so a JS caller cannot smuggle the
//   type past TypeScript.
// - paste telemetry carries metadata.length so the server can grade severity
//   (pastes of 200+ characters arrive as medium).

import { api, ApiRequestError } from './api'

export type MalpracticeEventType =
  | 'clipboard_copy'
  | 'clipboard_paste'
  | 'ctrl_c'
  | 'ctrl_v'
  | 'ctrl_shift_i'
  | 'other'

/** The only event types the server knows; report() refuses anything else. */
export const MALPRACTICE_EVENT_TYPES: readonly MalpracticeEventType[] = [
  'clipboard_copy',
  'clipboard_paste',
  'ctrl_c',
  'ctrl_v',
  'ctrl_shift_i',
  'other',
]

export const COALESCE_WINDOW_MS = 5000
export const MAX_EVENTS_PER_MINUTE = 30
export const RATE_LIMIT_BACKOFF_MS = 60_000
const BUCKET_WINDOW_MS = 60_000

export interface ReporterState {
  /** Last send timestamp per event type (coalesce key). */
  lastSentAt: Record<string, number>
  /** Start of the current one-minute bucket (0 = next send opens a new one). */
  windowStart: number
  /** Events sent inside the current bucket. */
  windowCount: number
  /** Epoch ms until which every send is suppressed after a 429. */
  backoffUntil: number
}

export function createReporterState(): ReporterState {
  return { lastSentAt: {}, windowStart: 0, windowCount: 0, backoffUntil: 0 }
}

/** Pure gate: coalesce window, per-minute bucket, post-429 backoff. */
export function shouldSend(state: ReporterState, type: string, nowMs: number): boolean {
  if (nowMs < state.backoffUntil) return false
  if (nowMs - state.windowStart < BUCKET_WINDOW_MS && state.windowCount >= MAX_EVENTS_PER_MINUTE) return false
  const last = state.lastSentAt[type]
  if (last !== undefined && nowMs - last < COALESCE_WINDOW_MS) return false
  return true
}

/** Pure reducer: advances the coalesce marker and the per-minute bucket. */
export function recordSend(state: ReporterState, type: string, nowMs: number): ReporterState {
  const newBucket = state.windowStart === 0 || nowMs - state.windowStart >= BUCKET_WINDOW_MS
  return {
    lastSentAt: { ...state.lastSentAt, [type]: nowMs },
    windowStart: newBucket ? nowMs : state.windowStart,
    windowCount: newBucket ? 1 : state.windowCount + 1,
    backoffUntil: state.backoffUntil,
  }
}

export interface ReportOptions {
  detail?: string
  metadata?: Record<string, unknown>
}

export class MalpracticeReporter {
  private state: ReporterState = createReporterState()

  /** Test hook: current gate decision without sending. */
  wouldSend(type: string, nowMs: number): boolean {
    return shouldSend(this.state, type, nowMs)
  }

  report(type: MalpracticeEventType, options: ReportOptions = {}): void {
    // Runtime allow-list: unknown types (e.g. repeated_suspicious_activity,
    // which only the server may synthesize) are dropped before any state or
    // network activity, even when a JS caller bypasses the TS union.
    if (!MALPRACTICE_EVENT_TYPES.includes(type)) return
    const now = Date.now()
    if (!shouldSend(this.state, type, now)) return
    this.state = recordSend(this.state, type, now)
    const body: Record<string, unknown> = { type }
    if (options.detail) body['detail'] = options.detail.slice(0, 1000)
    if (options.metadata) body['metadata'] = options.metadata
    // The api() wrapper owns auth and error normalization; the catch keeps
    // this fire-and-forget under every failure mode including 429.
    void api<{ ok: boolean }>('/v1/malpractice/events', { method: 'POST', body })
      .catch((err: unknown) => {
        if (err instanceof ApiRequestError && (err.status === 429 || err.code === 'AUTH_RATE_LIMITED')) {
          this.state = { ...this.state, backoffUntil: Date.now() + RATE_LIMIT_BACKOFF_MS }
        }
      })
  }
}

let singleton: MalpracticeReporter | null = null

export function getMalpracticeReporter(): MalpracticeReporter {
  if (!singleton) singleton = new MalpracticeReporter()
  return singleton
}

/** Module-level entry point for UI hooks; never throws, never returns. */
export function reportMalpractice(type: MalpracticeEventType, options: ReportOptions = {}): void {
  try {
    getMalpracticeReporter().report(type, options)
  } catch {
    // Telemetry must never break the interaction it observed.
  }
}
