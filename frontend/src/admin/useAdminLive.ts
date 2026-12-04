import { useQuery } from '@tanstack/react-query'
import { api } from '../lib/api'
import type { LiveOps } from '../lib/types'

/**
 * The shared 15s polling cadence (PDF-NIT-30): the "auto-refresh 15s" chips
 * and the hook's default interval read this one constant, so a label can
 * never claim a cadence the query does not run. Pages on a different cadence
 * (live operations: 5s) pass their interval explicitly and keep their own
 * chip text.
 */
export const LIVE_POLL_MS = 15_000

/**
 * ONE observer definition for the `['admin-live', eventId]` cache entry.
 *
 * Review fix (round 3, nit 9 + follow-up): the live-ops panel, the four-level
 * operations section and the scoreboard sections previously each declared a
 * useQuery with the same key but different queryFn casts and polling
 * intervals; react-query dedupes the fetch, but the duplicate observers left
 * the polling contract ambiguous. One hook, one typed queryFn; per-page
 * polling interval passed explicitly where it differs from LIVE_POLL_MS
 * (Dashboard live ops 5s, Scoreboard/Evaluations/Challenges on the shared
 * 15s default). Round 4 (PDF-MIN-15): the Evaluations pipeline section and
 * the Challenge tools page were the last inline useQuery declarations of
 * this key and now mount through this hook too, so it really is the single
 * observer. The shared context uses an empty string until a selection
 * exists; the query stays disabled until a real event id is available.
 */
export function useAdminLive(eventId: string, refetchInterval: number = LIVE_POLL_MS) {
  return useQuery({
    queryKey: ['admin-live', eventId],
    queryFn: () => api<LiveOps>(`/v1/admin/events/${eventId}/live`),
    refetchInterval,
    enabled: Boolean(eventId),
  })
}
