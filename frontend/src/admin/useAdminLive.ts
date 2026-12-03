import { useQuery } from '@tanstack/react-query'
import { api } from '../lib/api'
import type { LiveOps } from '../lib/types'

/**
 * ONE observer definition for the `['admin-live', eventId]` cache entry.
 *
 * Review fix (round 3, nit 9 + follow-up): the live-ops panel, the
 * four-level operations section and the scoreboard sections previously
 * each declared a useQuery with the same key but different queryFn casts
 * and polling intervals; react-query dedupes the fetch, but the duplicate
 * observers left the polling contract ambiguous. One hook, one typed
 * queryFn; per-page polling interval passed explicitly (Dashboard 5s,
 * Scoreboard 15s - one contract per page).
 */
export function useAdminLive(eventId: string, refetchInterval = 15_000) {
  return useQuery({
    queryKey: ['admin-live', eventId],
    queryFn: () => api<LiveOps>(`/v1/admin/events/${eventId}/live`),
    refetchInterval,
  })
}
