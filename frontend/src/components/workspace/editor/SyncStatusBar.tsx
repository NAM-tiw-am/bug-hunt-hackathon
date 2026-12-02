// Sync / deadline / lease status UI (v3.6 component 3, sections 6.3, 6.4,
// 10.1). Shows the honest sync state (server-saved vs local-only vs
// conflict), the deadline countdown with a pre-deadline warning, the
// lease-expiry warning, and - at freeze - the last durable revision while
// local-only work is excluded.

import { useMemo } from 'react'
import type { JSX } from 'react'
import { describeSyncPhase } from '../../../lib/workspace-sync/autosave'
import type { AutosaveSnapshot } from '../../../lib/workspace-sync/autosave'
import { leaseRecheckOutcome } from '../../../lib/workspace-sync/clipboard-policy'
import type { LeaseSnapshot, WorkspaceLevel } from '../../../lib/workspace-sync/clipboard-policy'
import { fmtCountdown, fmtDateTime } from '../../../lib/format'
import { Button, Chip } from '../../../ui/components'

const DEGRADE_WARNING_LEAD_MS = 5 * 60 * 1000

export function SyncStatusBar(props: {
  snapshot: AutosaveSnapshot | null
  /** Server-owned level deadline (ends_at_effective), epoch ms. */
  deadlineMs: number | null
  nowMs: number
  lease: LeaseSnapshot | null
  level: WorkspaceLevel
  /** True once the level froze; shows last durable revision. */
  frozen: boolean
  lastDurableRevision: number | null
  onFlushNow: () => void
  /** F-G-06/07: deadline poll state so a failed poll is visible and retryable. */
  deadlineStatus?: { status: 'idle' | 'polling' | 'failed'; attempts: number }
  onRetryDeadline?: () => void
}): JSX.Element {
  const { snapshot, deadlineMs, nowMs, lease, level, frozen, lastDurableRevision, onFlushNow, onRetryDeadline } = props
  const deadlineStatus = props.deadlineStatus ?? { status: 'idle' as const, attempts: 0 }
  const canRetryDeadline = deadlineStatus.status === 'failed' && deadlineStatus.attempts < 3

  const phaseInfo = useMemo(() => {
    if (!snapshot) return { label: 'Local workspace', tone: 'muted' as const, serverSaved: false }
    return describeSyncPhase(snapshot)
  }, [snapshot])

  const leaseState = leaseRecheckOutcome(lease, nowMs)
  const msLeft = deadlineMs === null ? null : deadlineMs - nowMs
  const nearDeadline = msLeft !== null && msLeft > 0 && msLeft <= DEGRADE_WARNING_LEAD_MS

  return (
    <div
      className="stack"
      style={{ gap: 6 }}
      role="status"
      aria-label={`Workspace sync and deadline status (level ${level} clipboard policy)`}
    >
      <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
        <Chip tone={phaseInfo.tone} title="Server-saved means the matching durable receipt exists.">
          {phaseInfo.label}
        </Chip>
        {snapshot && snapshot.unsentCount > 0 && (
          <Chip tone="warn" title="Queued changes are kept in IndexedDB until the server acknowledges them.">
            {`${snapshot.unsentCount} change${snapshot.unsentCount === 1 ? '' : 's'} queued`}
          </Chip>
        )}
        {snapshot?.conflict && <Chip tone="danger">conflict</Chip>}
        {lastDurableRevision !== null && (
          <span className="small muted">{`last durable revision: ${lastDurableRevision}`}</span>
        )}
        <button
          type="button"
          className="btn btn-sm"
          onClick={onFlushNow}
          disabled={frozen}
          aria-label="Save now"
        >
          Save now
        </button>
        {deadlineMs !== null && (
          <span className="small muted" style={{ marginLeft: 'auto' }}>
            {`level deadline ${fmtDateTime(new Date(deadlineMs).toISOString())} - ${fmtCountdown(msLeft)} left`}
          </span>
        )}
      </div>

      {/* MAJOR 2: the engine's last failure is rendered where the sync state
          surfaces, so a parked or errored save is never invisible. */}
      {snapshot?.lastError && (
        <div className="small" role="alert" style={{ color: 'var(--danger)' }}>
          {`Last save problem: ${snapshot.lastError}${snapshot.parkedReauth ? ' - waiting for lease re-authorization; saving resumes automatically.' : ''}`}
        </div>
      )}

      {leaseState === 'lease-expired' && !frozen && (
        <div className="banner banner-tone-warn" role="alert">
          <span className="banner-title">Write lease expired</span>
          <div className="small">
            Your write lease is no longer valid, so the server will reject further saves until it is renewed.
            Your edits are kept locally and labeled local only, not server-saved.
          </div>
        </div>
      )}

      {deadlineStatus.status === 'failed' && !frozen && (
        <div className="banner banner-tone-warn" role="alert">
          <span className="banner-title">Deadline status unavailable</span>
          <div className="small">
            The server deadline could not be refreshed, so the countdown may be out of date.
            {canRetryDeadline ? ' Retry the refresh to get the current server time.' : ''}
          </div>
          {canRetryDeadline && (
            <Button size="sm" onClick={onRetryDeadline}>
              Retry
            </Button>
          )}
        </div>
      )}

      {nearDeadline && !frozen && (
        <div className="banner banner-tone-warn" role="alert">
          <span className="banner-title">Deadline approaching</span>
          <div className="small">
            Local-only changes that do not reach the server before the deadline fence are excluded from the
            frozen tree. Save now to make sure your work is durable.
          </div>
        </div>
      )}

      {frozen && (
        <div className="banner banner-tone-info" role="alert">
          <span className="banner-title">Level frozen</span>
          <div className="small">
            {lastDurableRevision !== null
              ? `The level is frozen at server revision ${lastDurableRevision}. Local-only edits that never reached the server are excluded from the frozen tree and kept only in this browser's history.`
              : 'The level is frozen. Local-only edits that never reached the server are excluded from the frozen tree.'}
          </div>
        </div>
      )}
    </div>
  )
}
