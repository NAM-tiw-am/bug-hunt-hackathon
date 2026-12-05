// Shared staff-announcements feed for the admin shell bell and the
// Notification Centre page. Source of truth is GET /v1/announcements, which
// resolves the caller's tenant event server-side and filters the audience:
// staff roles receive audience 'all', 'participants' and 'staff'.
//
// "Mark read" has no server state (the announcements API is a rolling feed),
// so read-state is a cosmetic local Set of ids in localStorage. Only the ids
// are stored, never feed content, and the list is bounded so the key cannot
// grow without limit.

import { useQuery } from '@tanstack/react-query'
import { api } from '../lib/api'
import { useSelectedEvent } from './SelectedEvent'
import type { Announcement } from '../lib/types'

export type StaffAnnouncement = Announcement

const READ_KEY = 'bhctf.admin.announcement_reads.v1'
const READ_LIMIT = 500

export interface StaffAnnouncementsPage {
  event_id: string
  announcements: Announcement[]
  next_cursor: string | null
}

export function useStaffAnnouncements(limit = 50) {
  // F-06 (audit): the endpoint resolves the caller's event server-side, and
  // without an explicit event_id it falls back to the tenant's latest ACTIVE
  // event - 404ing for the whole preparation phase (status configured/draft)
  // and ignoring the console's selected event in multi-event tenants. The
  // console always tracks a selected event, so send it explicitly; the
  // endpoint accepts an event_id in any status and enforces tenant scoping.
  const { eventId } = useSelectedEvent()
  return useQuery({
    queryKey: ['staff-announcements', eventId, limit],
    queryFn: () =>
      api<StaffAnnouncementsPage>(`/v1/announcements?limit=${limit}&event_id=${encodeURIComponent(eventId)}`),
    enabled: eventId.length > 0,
    refetchInterval: 30_000,
    staleTime: 15_000,
  })
}

function readStore(): string[] {
  try {
    const raw = window.localStorage.getItem(READ_KEY)
    const parsed: unknown = raw ? JSON.parse(raw) : []
    return Array.isArray(parsed) ? parsed.filter((x): x is string => typeof x === 'string') : []
  } catch {
    return []
  }
}

function writeStore(ids: string[]): void {
  try {
    window.localStorage.setItem(READ_KEY, JSON.stringify(ids.slice(-READ_LIMIT)))
  } catch {
    // storage unavailable: read-state simply does not persist
  }
}

export function loadReadAnnouncementIds(): Set<string> {
  return new Set(readStore())
}

export function markAnnouncementRead(id: string): void {
  const ids = readStore()
  if (!ids.includes(id)) {
    ids.push(id)
    writeStore(ids)
  }
}

export function markAllAnnouncementsRead(ids: string[]): void {
  const existing = readStore()
  const merged = new Set(existing)
  for (const id of ids) merged.add(id)
  writeStore([...merged])
}
