import type { Participant } from './types'

export function participantsForTeam(teamId: string, participants: Participant[]): Participant[] {
  return participants.filter((p) => p.teamId === teamId && p.participationStatus !== 'removed')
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
