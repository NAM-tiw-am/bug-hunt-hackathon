// Formatting helpers (REM-039): wall-clock rendering uses the ACTIVE EVENT's
// IANA timezone instead of a hard-coded Asia/Kolkata. The active zone is
// installed by setEventTimezone() (called from useEventTimezone in
// event-session.ts, wired in App.tsx) and defaults to Asia/Kolkata while no
// event payload has arrived. Note the backend field gap: /v1/state does not
// carry the event timezone; only /v1/public/event (and admin event records)
// do, so the fallback stays the documented default until that loads.
//
// REM-052: documented in docs/API_REFERENCE.md - keep in sync.
//
// The zone label is the numeric UTC offset (e.g. GMT+5:30) rather than a
// literal "IST", so DST-observing zones render their actual offset.

export const EVENT_TIMEZONE_FALLBACK = 'Asia/Kolkata'

let activeTimezone = EVENT_TIMEZONE_FALLBACK

/** Install the active event's IANA timezone for every display formatter. */
export function setEventTimezone(timeZone: string | null | undefined): void {
  if (typeof timeZone !== 'string' || timeZone.length === 0 || timeZone === activeTimezone) return
  activeTimezone = timeZone
  formatterCache.clear()
}

export function getEventTimezone(): string {
  return activeTimezone
}

/* ---------- formatter cache (per timezone) ---------- */

const formatterCache = new Map<string, Intl.DateTimeFormat>()

function formatter(timeZone: string, options: Intl.DateTimeFormatOptions): Intl.DateTimeFormat {
  const key = `${timeZone}|${JSON.stringify(options)}`
  let fmt = formatterCache.get(key)
  if (fmt === undefined) {
    fmt = new Intl.DateTimeFormat('en-GB', { timeZone, ...options })
    formatterCache.set(key, fmt)
  }
  return fmt
}

/** Short UTC-offset label for a zone ("GMT+5:30"); the IANA name if unsupported. */
function zoneLabel(timeZone: string): string {
  try {
    const parts = new Intl.DateTimeFormat('en-GB', { timeZone, timeZoneName: 'shortOffset' }).formatToParts(new Date())
    const name = parts.find((part) => part.type === 'timeZoneName')?.value
    if (name) return name
  } catch {
    // Older engines without timeZoneName:'shortOffset': fall back to the name.
  }
  return timeZone
}

const DATE_OPTS: Intl.DateTimeFormatOptions = { day: '2-digit', month: 'short', year: 'numeric' }
const TIME_OPTS: Intl.DateTimeFormatOptions = { hour: '2-digit', minute: '2-digit', hour12: false }
const FULL_OPTS: Intl.DateTimeFormatOptions = {
  weekday: 'short',
  day: '2-digit',
  month: 'short',
  year: 'numeric',
  hour: '2-digit',
  minute: '2-digit',
  hour12: false,
}

export function fmtDate(iso: string | null | undefined, timeZone: string = activeTimezone): string {
  if (!iso) return 'not set'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return 'not set'
  return `${formatter(timeZone, DATE_OPTS).format(d)} ${zoneLabel(timeZone)}`
}

export function fmtTime(iso: string | null | undefined, timeZone: string = activeTimezone): string {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  return `${formatter(timeZone, TIME_OPTS).format(d)} ${zoneLabel(timeZone)}`
}

export function fmtDateTime(iso: string | null | undefined, timeZone: string = activeTimezone): string {
  if (!iso) return 'not set'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return 'not set'
  return `${formatter(timeZone, FULL_OPTS).format(d)} ${zoneLabel(timeZone)}`
}

/** Split a proposed date (no live event published) into event-zone parts. */
export function proposedDateLabel(): string {
  // 6 December 2026, morning session, Asia/Kolkata (the documented default
  // zone for the club proposal until the event record publishes its own).
  const d = new Date('2026-12-06T10:00:00+05:30')
  return `${formatter(EVENT_TIMEZONE_FALLBACK, FULL_OPTS).format(d)} ${zoneLabel(EVENT_TIMEZONE_FALLBACK)}`
}

export function fmtBytes(n: number): string {
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KiB`
  return `${(n / (1024 * 1024)).toFixed(2)} MiB`
}

export function fmtPoints(n: number | null | undefined): string {
  if (n === null || n === undefined || Number.isNaN(n)) return '0'
  const rounded = Math.round(n * 100) / 100
  return Number.isInteger(rounded) ? String(rounded) : rounded.toFixed(2)
}

/** Milliseconds between the server clock and this browser at fetch time. */
export function clockOffset(serverIso: string): number {
  return new Date(serverIso).getTime() - Date.now()
}

export function nowWithOffset(offsetMs: number): number {
  return Date.now() + offsetMs
}

export type CountdownPhase = 'idle' | 'normal' | 'warning' | 'critical' | 'expired'

export function countdownPhase(msLeft: number | null): CountdownPhase {
  if (msLeft === null) return 'idle'
  if (msLeft <= 0) return 'expired'
  if (msLeft <= 2 * 60_000) return 'critical'
  if (msLeft <= 10 * 60_000) return 'warning'
  return 'normal'
}

/** hh:mm:ss (or d hh:mm:ss beyond 24h), never negative. */
export function fmtCountdown(msLeft: number | null): string {
  if (msLeft === null) return '--:--:--'
  const s = Math.max(0, Math.floor(msLeft / 1000))
  const days = Math.floor(s / 86400)
  const hours = Math.floor((s % 86400) / 3600)
  const mins = Math.floor((s % 3600) / 60)
  const secs = s % 60
  const pad = (n: number) => String(n).padStart(2, '0')
  if (days > 0) return `${days}d ${pad(hours)}:${pad(mins)}:${pad(secs)}`
  return `${pad(hours)}:${pad(mins)}:${pad(secs)}`
}
