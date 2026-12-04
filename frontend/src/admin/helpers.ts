/**
 * Shared per-page page sizes (Q11: the 50/100/500 limits used to be magic
 * numbers repeated in each page; one constant per concern keeps them
 * identical). Values match the backend bounds (incidents: 1..100, audit:
 * server clamps at the auditCap used by the Load more control).
 */
export const PAGE_SIZES = {
  /** Review queue page (cursor pagination, Evaluations monitor view). */
  reviewQueue: 50,
  /** Malpractice incidents page (offset pagination; backend accepts 1..100). */
  incidents: 50,
  /** Dashboard disputes page (offset pagination). */
  disputes: 50,
  /** Audit log page size on the dashboard and the malpractice audit tab. */
  audit: 100,
  /** Dashboard audit log row clamp; Load more disables here (R4). */
  auditCap: 500,
} as const

/** Return the next Dashboard audit window, clamped to the backend cap. */
export function nextAuditLimit(current: number): number {
  return Math.min(PAGE_SIZES.auditCap, current + PAGE_SIZES.audit)
}

/** Cancel the old events request before selecting a created id and refreshing the list. */
export async function refreshEventsAfterCreate(
  cancelPendingList: () => Promise<unknown>,
  onCreated: (eventId: string) => void,
  refreshList: () => Promise<unknown>,
  eventId: string,
): Promise<void> {
  await cancelPendingList()
  onCreated(eventId)
  await refreshList()
}

/**
 * True when the trimmed input is a plain decimal literal with at most two
 * fraction digits (e.g. '1.1', '-0.05', '8.20').
 *
 * Float math breaks the scaled-equality check it replaces
 * (`Math.round(x * 100) === x * 100` is false for 1.1 because
 * 1.1 * 100 === 110.00000000000001), which permanently disabled Confirm for
 * perfectly valid amounts (review round 3, M3). Matching the string shape is
 * exact and mirrors the backend Decimal quantize(0.01) domain; the numeric
 * range check stays with the caller.
 */
export function hasAtMostTwoDecimals(value: string): boolean {
  return /^-?\d+(\.\d{1,2})?$/.test(value.trim())
}

/**
 * Combined points-validity gate for the ledger-touching amount inputs
 * (review round 4, MAJ-6 support): string-shape two-decimal check plus the
 * numeric bounds. The bounds are encoded at the call sites from the backend
 * models, not here:
 *   - ManualAdjustmentIn (POST /v1/admin/adjustments): nonzero, +/-10000;
 *   - PenaltyIn (POST /v1/admin/incidents/{id}/penalty): gt 0, le 99999999.99;
 *   - DisputeResolveIn.adjust_points: finite, |x| <= 99999999.99 (a zero is
 *     accepted server-side as "no adjustment").
 * `requireNonZero` is only set where the backend demands it (manual
 * adjustments); a bounded min like PenaltyIn's 0.01 already excludes zero.
 */
export function pointsInputValid(
  raw: string,
  opts: { min: number; max: number; requireNonZero?: boolean },
): boolean {
  if (!hasAtMostTwoDecimals(raw)) return false
  const value = Number(raw)
  if (!Number.isFinite(value)) return false
  if (value < opts.min || value > opts.max) return false
  if (opts.requireNonZero && value === 0) return false
  return true
}
