// REM-073: pre-event system check card (LB-02). Pure client-side capability
// probes; no backend required beyond the state poll the dashboard already
// performs (clock skew needs /v1/state server_time).
//
// Checks: browser online, localStorage writable, IndexedDB writable, minimum
// viewport width (warn-only), JS enabled (implicit - the card renders only
// when JS runs), clock skew vs server_time (warn past 120 s), WebCrypto.
// Results render as PASS / WARN / FAIL with a "safe to enter" summary. Only
// hard capability loss (storage/crypto) or being offline is FAIL; warnings
// never block entry by themselves, matching the finding's guidance that
// non-essential device characteristics must not block.

import { useCallback, useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api } from '../../lib/api'
import type { StateResponse } from '../../lib/types'
import { CheckRow, Chip, Panel } from '../../ui/components'

type CheckState = 'pass' | 'warn' | 'fail'

interface PreFlightResult {
  key: string
  label: string
  state: CheckState
  detail: string
}

const MIN_VIEWPORT_WIDTH = 360
const CLOCK_SKEW_LIMIT_S = 120

function probeLocalStorage(): PreFlightResult {
  const base = { key: 'localStorage', label: 'Local storage writable' }
  try {
    const probeKey = 'bhctf.preflight.probe'
    window.localStorage.setItem(probeKey, '1')
    const roundTrip = window.localStorage.getItem(probeKey)
    window.localStorage.removeItem(probeKey)
    if (roundTrip !== '1') {
      return { ...base, state: 'fail', detail: 'Storage writes do not persist; drafts cannot be saved on this device.' }
    }
    return { ...base, state: 'pass', detail: 'Saved locally between visits.' }
  } catch {
    return { ...base, state: 'fail', detail: 'Local storage is blocked or full. Fix browser settings before entering a timed level.' }
  }
}

function probeIndexedDB(): Promise<PreFlightResult> {
  const base = { key: 'indexeddb', label: 'IndexedDB (workspace drafts)' }
  return new Promise<PreFlightResult>((resolve) => {
    let settled = false
    const finish = (r: PreFlightResult) => {
      if (!settled) {
        settled = true
        resolve(r)
      }
    }
    try {
      if (typeof indexedDB === 'undefined') {
        finish({ ...base, state: 'fail', detail: 'IndexedDB is unavailable; workspace drafts cannot be saved on this device.' })
        return
      }
      const openReq = indexedDB.open('bhctf-preflight-probe')
      openReq.onsuccess = () => {
        const db = openReq.result
        db.close()
        finish({ ...base, state: 'pass', detail: 'Workspace drafts and the offline queue persist here.' })
      }
      openReq.onerror = () => {
        finish({ ...base, state: 'fail', detail: 'IndexedDB open failed (blocked or quota). Workspace drafts will not survive a reload.' })
      }
      openReq.onblocked = () => {
        finish({ ...base, state: 'warn', detail: 'An old tab holds the database lock; close other tabs of this site.' })
      }
    } catch {
      finish({ ...base, state: 'fail', detail: 'IndexedDB threw on open; workspace drafts cannot be saved.' })
    }
  })
}

function probeWebCrypto(): PreFlightResult {
  const ok = typeof crypto !== 'undefined' && typeof crypto.subtle !== 'undefined' && typeof crypto.randomUUID === 'function'
  return {
    key: 'webcrypto',
    label: 'WebCrypto available',
    state: ok ? 'pass' : 'fail',
    detail: ok
      ? 'Random UUIDs and secure hashing are available.'
      : 'crypto.subtle is missing. Submission receipts require a secure (https/localhost) context.',
  }
}

function probeViewport(): PreFlightResult {
  const width = typeof window !== 'undefined' ? window.innerWidth : 0
  return {
    key: 'viewport',
    label: `Viewport width (minimum ${MIN_VIEWPORT_WIDTH}px)`,
    state: width >= MIN_VIEWPORT_WIDTH ? 'pass' : 'warn',
    detail:
      width >= MIN_VIEWPORT_WIDTH
        ? `${width}px wide.`
        : `${width}px wide. Widen the window or rotate the device; the workspace is unusable below ${MIN_VIEWPORT_WIDTH}px but this alone does not block entry.`,
  }
}

function probeOnline(): PreFlightResult {
  const online = typeof navigator === 'undefined' ? false : navigator.onLine
  return {
    key: 'online',
    label: 'Network reachable',
    state: online ? 'pass' : 'fail',
    detail: online
      ? 'Browser reports a live connection.'
      : 'The browser is offline. Queued submissions retry automatically once you reconnect.',
  }
}

function probeClockSkew(serverTimeIso: string | null): PreFlightResult {
  const base = { key: 'clock', label: 'Clock vs server time' }
  if (serverTimeIso === null) {
    return { ...base, state: 'warn', detail: 'Could not read the server clock for comparison.' }
  }
  const skewMs = new Date(serverTimeIso).getTime() - Date.now()
  if (Number.isNaN(skewMs)) {
    return { ...base, state: 'warn', detail: 'Server time unparsable; cannot compare clocks.' }
  }
  const skewS = Math.round(Math.abs(skewMs) / 1000)
  if (skewS > CLOCK_SKEW_LIMIT_S) {
    return {
      ...base,
      state: 'warn',
      detail: `This device is ${skewS}s ${skewMs < 0 ? 'behind' : 'ahead of'} the server clock. Countdowns use server time, so keep an eye on the server countdown, not the device clock.`,
    }
  }
  return { ...base, state: 'pass', detail: `Within ${CLOCK_SKEW_LIMIT_S}s of the server clock.` }
}

export function PreFlightCheckCard({ serverTimeIso }: { serverTimeIso: string | null }) {
  // Viewport width needs a resize listener to stay honest.
  const [results, setResults] = useState<PreFlightResult[]>([])

  const runChecks = useCallback(
    async (serverIso: string | null): Promise<PreFlightResult[]> => {
      const idb = await probeIndexedDB()
      return [
        probeOnline(),
        probeLocalStorage(),
        idb,
        probeViewport(),
        probeWebCrypto(),
        // JS enabled is implicit: this component only runs in a JS context.
        {
          key: 'js',
          label: 'JavaScript enabled',
          state: 'pass',
          detail: 'The application is running scripts (implicit pass).',
        },
        probeClockSkew(serverIso),
      ]
    },
    [],
  )

  useEffect(() => {
    void runChecks(serverTimeIso).then(setResults)
  }, [runChecks, serverTimeIso])

  const refresh = useCallback(() => {
    void runChecks(serverTimeIso).then(setResults)
  }, [runChecks, serverTimeIso])

  useEffect(() => {
    const onResize = () => refresh()
    window.addEventListener('resize', onResize)
    return () => window.removeEventListener('resize', onResize)
  }, [refresh])

  const failures = results.filter((r) => r.state === 'fail')
  const warnings = results.filter((r) => r.state === 'warn')
  const safe = results.length > 0 && failures.length === 0
  const summary =
    results.length === 0
      ? 'Running checks...'
      : failures.length > 0
        ? `${failures.length} check${failures.length === 1 ? '' : 's'} failed. Fix these before entering a timed level.`
        : warnings.length > 0
          ? `Safe to enter. ${warnings.length} warning${warnings.length === 1 ? '' : 's'} to review.`
          : 'Safe to enter. All checks passed.'

  return (
    <Panel
      exhibit="EX-PRE"
      title="System check"
      actions={
        <button type="button" className="btn btn-sm" onClick={refresh}>
          Re-run checks
        </button>
      }
      as="aside"
    >
      <div className="stack" style={{ gap: 8 }}>
        <p className="muted small" style={{ margin: 0 }}>
          Runs before the event: network, storage, viewport, clock and crypto on this device. Warnings never block entry;
          failures mark capabilities the timed levels actually need.
        </p>
        {results.map((r) => (
          <CheckRow
            key={r.key}
            ok={r.state === 'pass'}
            label={r.label}
            detail={r.detail}
            action={<Chip tone={r.state === 'pass' ? 'ok' : r.state === 'warn' ? 'warn' : 'danger'}>{r.state.toUpperCase()}</Chip>}
          />
        ))}
        <div
          className={`banner ${failures.length > 0 ? 'banner-tone-warn' : 'banner-tone-ok'}`}
          role="status"
        >
          <span className="banner-title">{safe ? 'Safe to enter' : 'Not safe to enter yet'}</span>
          <div className="small">{summary}</div>
        </div>
      </div>
    </Panel>
  )
}

/**
 * Standalone wrapper that fetches /v1/state for the server clock when the
 * parent does not already hold it. Reuses the shared ['state'] query cache.
 */
export default function PreFlightCheck() {
  const stateQ = useQuery({
    queryKey: ['state'],
    queryFn: () => api<StateResponse>('/v1/state'),
    staleTime: 30_000,
  })
  return <PreFlightCheckCard serverTimeIso={stateQ.data?.server_time ?? null} />
}
