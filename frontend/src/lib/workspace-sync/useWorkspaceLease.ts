// Workspace lease lifecycle (v3.6 section 6.2): issue on workspace entry,
// renew at ~60% of the lease TTL, re-issue when the server rejects the
// renewal, and clear the active lease on unmount or session revocation.
//
// Shipped contract (workspace.py issue_workspace_lease /
// renew_workspace_lease, routers/workspace.py):
//   POST /v1/workspaces/lease          {level_no}          -> WorkspaceLease
//   POST /v1/workspaces/{id}/lease/renew {lease_token}     -> WorkspaceLease
// The stored lease is the single source the autosave PATCH header
// (X-Workspace-Lease) and the notify socket (?token=) read, and its
// workspace_id/revision/state_hash are the sync descriptor source (the
// levels workspace response never carries those fields). Its workspace
// status - refreshed on every renewal and mirrored by the GET
// /v1/workspaces descriptor - is likewise the ONLY frozen signal the
// client has (MINOR 8): the levels workspace response carries no frozen flag.
//
// The lifecycle lives in a plain controller factory so tests drive it with
// injected issue/renew functions and timers; the React hook is a thin wrapper.

import { useEffect, useState } from 'react'
import {
  fetchWorkspaces,
  issueWorkspaceLease,
  renewWorkspaceLease,
  setActiveWorkspaceLease,
  storeActiveWorkspaceLease,
} from '../workspace-api'
import type { WorkspaceDescriptor, WorkspaceLease } from '../workspace-api'
import { ApiRequestError, isSessionRevoked, onSessionRevoked } from '../api'

/** Renew at ~60 percent of the observed TTL (well before the expiry fence). */
export const LEASE_RENEW_FRACTION = 0.6
/** Minimum renewal delay so a tiny TTL cannot spin the endpoint. */
export const LEASE_RENEW_MIN_MS = 1000
/** Re-issue retry cadence after a failed issuance (bounded, not a hot loop). */
export const LEASE_REISSUE_RETRY_MS = 5000

/**
 * Codes (and 401/4401 statuses) that mean the lease itself is no longer
 * acceptable: renewal cannot help, only a fresh issue can.
 */
const LEASE_REISSUE_CODES = new Set(['WORKSPACE_LEASE_EXPIRED', 'AUTH_FORBIDDEN'])

/** Recovery decision after a failed renewal: re-issue now or retry later. */
export function leaseRecoveryAction(err: unknown): 'reissue' | 'retry-later' {
  if (err instanceof ApiRequestError) {
    if (LEASE_REISSUE_CODES.has(err.code)) return 'reissue'
    if (err.status === 401 || err.status === 4401) return 'reissue'
  }
  return 'retry-later'
}

/**
 * MINOR 8: frozen derives from the SERVER workspace status, which rides the
 * lease record (re-issued/renewed responses re-read it) and the GET
 * /v1/workspaces descriptor. The backend workspace_state vocabulary is
 * open | frozen; a frozen descriptor is what a page sees on mount (the lease
 * issue gate refuses frozen workspaces), a frozen lease record is what a
 * renewal returns after the level froze mid-session.
 */
export function workspaceFrozenFromView(view: Pick<WorkspaceLeaseView, 'lease' | 'descriptor'>): boolean {
  return view.lease?.status === 'frozen' || view.descriptor?.status === 'frozen'
}

/**
 * Renewal delay: ~60% of the observed TTL (expiry minus issue time), floored
 * so a tiny or already-stale TTL cannot spin the endpoint. Returns 0 when the
 * lease is already expired at the clock: re-issue immediately.
 */
export function leaseRenewalDelayMs(leaseExpiresAt: string, issuedAtMs: number, nowMs: number): number {
  const expiresAtMs = Date.parse(leaseExpiresAt)
  if (Number.isNaN(expiresAtMs)) return LEASE_RENEW_MIN_MS
  const ttl = expiresAtMs - issuedAtMs
  if (expiresAtMs <= nowMs) return 0
  return Math.max(LEASE_RENEW_MIN_MS, Math.round(ttl * LEASE_RENEW_FRACTION))
}

export type WorkspaceLeaseState = 'issuing' | 'active' | 'renewing' | 'error' | 'stopped'

export interface WorkspaceLeaseView {
  /** The current lease record (null until the first issue succeeds). */
  lease: WorkspaceLease | null
  /** GET /v1/workspaces descriptor for this level, when the list answered. */
  descriptor: WorkspaceDescriptor | null
  state: WorkspaceLeaseState
  error: string | null
}

export interface WorkspaceLeaseControllerOptions {
  levelNo: number
  now?: () => number
  timers?: {
    setTimeout(fn: () => void, ms: number): unknown
    clearTimeout(handle: unknown): void
  }
  /** Injectable seams (tests); production uses the shipped API client. */
  issueLease?: (levelNo: number) => Promise<WorkspaceLease>
  renewLease?: (workspaceId: string, leaseToken: string) => Promise<WorkspaceLease>
  listWorkspaces?: () => Promise<{ workspaces: WorkspaceDescriptor[] }>
}

function defaultTimers() {
  return {
    setTimeout: (fn: () => void, ms: number) => window.setTimeout(fn, ms),
    clearTimeout: (handle: unknown) => window.clearTimeout(handle as number),
  }
}

export function createWorkspaceLeaseController(
  options: WorkspaceLeaseControllerOptions,
): { stop(): void; revoke(reason: string): void; subscribe(listener: (view: WorkspaceLeaseView) => void): () => void; getView(): WorkspaceLeaseView } {
  const now = options.now ?? (() => Date.now())
  const timers = options.timers ?? defaultTimers()
  const issue = options.issueLease ?? issueWorkspaceLease
  const renew = options.renewLease ?? renewWorkspaceLease
  const list = options.listWorkspaces ?? fetchWorkspaces

  let view: WorkspaceLeaseView = { lease: null, descriptor: null, state: 'issuing', error: null }
  const listeners = new Set<(view: WorkspaceLeaseView) => void>()
  let timer: unknown = null
  let stopped = false
  /**
   * Set by revoke(): unlike stop() the lifecycle was already running, so an
   * issue/renew promise may still be in flight. A late resolution must never
   * re-install the token or re-arm the renewal timer (MINOR 6).
   */
  let revoked = false

  const setView = (patch: Partial<WorkspaceLeaseView>): void => {
    view = { ...view, ...patch }
    for (const listener of listeners) {
      try {
        listener(view)
      } catch {
        // A broken UI listener must not break the lease lifecycle.
      }
    }
  }

  const clearTimer = (): void => {
    if (timer !== null) {
      timers.clearTimeout(timer)
      timer = null
    }
  }

  const armRenewal = (lease: WorkspaceLease): void => {
    clearTimer()
    if (stopped || revoked) return
    const issuedAtMs = now()
    const delay = leaseRenewalDelayMs(lease.lease_expires_at, issuedAtMs, issuedAtMs)
    timer = timers.setTimeout(() => {
      timer = null
      void renewNow()
    }, delay)
  }

  const storeLease = (lease: WorkspaceLease, state: WorkspaceLeaseState): void => {
    storeActiveWorkspaceLease(lease)
    setView({ lease, state, error: null })
    armRenewal(lease)
  }

  const reissue = (): void => {
    if (stopped || revoked) return
    setView({ state: 'issuing' })
    void issue(options.levelNo)
      .then((lease) => {
        if (stopped || revoked) return
        storeLease(lease, 'active')
      })
      .catch((err: unknown) => {
        if (stopped || revoked) return
        const message = err instanceof Error ? err.message : 'lease issue failed'
        setActiveWorkspaceLease(null)
        setView({ state: 'error', error: message })
        clearTimer()
        timer = timers.setTimeout(() => {
          timer = null
          reissue()
        }, LEASE_REISSUE_RETRY_MS)
      })
  }

  const renewNow = (): void => {
    if (stopped || revoked) return
    const lease = view.lease
    if (!lease) {
      reissue()
      return
    }
    setView({ state: 'renewing' })
    void renew(lease.workspace_id, lease.lease_token)
      .then((next) => {
        if (stopped || revoked) return
        storeLease(next, 'active')
      })
      .catch((err: unknown) => {
        if (stopped || revoked) return
        // An expired/forbidden lease cannot renew: a fresh issue is the only
        // recovery. Anything else retries on the bounded cadence.
        if (leaseRecoveryAction(err) === 'reissue') {
          reissue()
          return
        }
        const message = err instanceof Error ? err.message : 'lease renew failed'
        setView({ state: 'error', error: message })
        clearTimer()
        timer = timers.setTimeout(() => {
          timer = null
          reissue()
        }, LEASE_REISSUE_RETRY_MS)
      })
  }

  // Start: resolve this level's workspace descriptor (informational fallback
  // for the UI) and issue the lease. The lease response itself carries the
  // authoritative workspace_id/revision/state_hash.
  void list()
    .then((res) => {
      if (stopped) return
      const descriptor = res.workspaces.find((w) => w.level_no === options.levelNo) ?? null
      setView({ descriptor })
    })
    .catch(() => {
      // The list endpoint is an optimization; the lease response is the
      // descriptor source of truth. Proceed with issuance.
    })
  reissue()

  return {
    subscribe(listener: (view: WorkspaceLeaseView) => void): () => void {
      listeners.add(listener)
      listener(view)
      return () => {
        listeners.delete(listener)
      }
    },
    getView(): WorkspaceLeaseView {
      return view
    },
    /** Session revoked or logged out: drop the lease immediately. */
    revoke(reason: string): void {
      // MINOR 6: mark the lifecycle revoked so an issue/renew promise that
      // resolves right after this call cannot re-install the token or re-arm
      // the renewal timer behind the user's back.
      revoked = true
      clearTimer()
      setActiveWorkspaceLease(null)
      setView({ state: 'error', error: reason })
    },
    stop(): void {
      stopped = true
      clearTimer()
      setActiveWorkspaceLease(null)
      setView({ state: 'stopped' })
    },
  }
}

export interface UseWorkspaceLeaseOptions {
  /** Server-owned editable level (3-4) from the levels workspace response. */
  levelNo: number | null
  enabled: boolean
  now?: () => number
  /** Injectable seams (tests); production uses the shipped API client. */
  issueLease?: (levelNo: number) => Promise<WorkspaceLease>
  renewLease?: (workspaceId: string, leaseToken: string) => Promise<WorkspaceLease>
  listWorkspaces?: () => Promise<{ workspaces: WorkspaceDescriptor[] }>
}

/**
 * Own the workspace lease for one mounted level workspace: issue on entry,
 * renew at ~60% of the TTL, re-issue when the renewal is refused, clear the
 * active lease on unmount and on session revocation (logout/revoke path).
 */
export function useWorkspaceLease(options: UseWorkspaceLeaseOptions): WorkspaceLeaseView {
  const { levelNo, enabled } = options
  const [view, setView] = useState<WorkspaceLeaseView>({ lease: null, descriptor: null, state: 'issuing', error: null })

  useEffect(() => {
    if (!enabled || levelNo === null) {
      setActiveWorkspaceLease(null)
      setView({ lease: null, descriptor: null, state: 'stopped', error: null })
      return
    }
    const controller = createWorkspaceLeaseController({
      levelNo,
      now: options.now,
      issueLease: options.issueLease,
      renewLease: options.renewLease,
      listWorkspaces: options.listWorkspaces,
    })
    const unsubscribe = controller.subscribe(setView)
    // Revoke/logout path: a revoked session invalidates the lease for every
    // consumer; drop it immediately.
    const onRevoked = (): void => controller.revoke('session revoked; workspace lease dropped')
    let unsubscribeRevoked: (() => void) | null = null
    if (isSessionRevoked()) controller.revoke('session revoked; workspace lease dropped')
    else unsubscribeRevoked = onSessionRevoked(onRevoked)
    return () => {
      unsubscribe()
      unsubscribeRevoked?.()
      controller.stop()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [enabled, levelNo])

  return view
}
