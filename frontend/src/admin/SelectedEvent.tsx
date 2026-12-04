import { createContext, useContext, useEffect, useMemo, useState } from 'react'
import type { ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api } from '../lib/api'
import type { AdminEvent } from '../lib/types'

// F2 review fix: one shared selected event for the shell and every admin
// page that surfaces an event selector, so the header chip and the
// open-incident badge always reflect the event the organizer is actually
// working on (not "the first seeded event"). The choice persists per browser
// and defaults to the persisted id, then the live event, then the seeded
// first event. All event-scoped admin pages consume this context.

const SELECTED_EVENT_KEY = 'bhctf.admin.selectedEvent.v1'

function loadPersistedEventId(): string {
  try {
    return window.localStorage.getItem(SELECTED_EVENT_KEY) ?? ''
  } catch {
    // storage unavailable: the selection stays in-memory for this session
    return ''
  }
}

interface SelectedEventContextValue {
  events: AdminEvent[]
  event: AdminEvent | null
  eventId: string
  setEventId: (id: string) => void
  isLoading: boolean
}

const SelectedEventContext = createContext<SelectedEventContextValue>({
  events: [],
  event: null,
  eventId: '',
  setEventId: () => {},
  isLoading: false,
})

const EMPTY_EVENTS: AdminEvent[] = []

export function SelectedEventProvider({ children }: { children: ReactNode }) {
  const eventsQ = useQuery({
    queryKey: ['admin-events'],
    queryFn: () => api<{ events: AdminEvent[] }>('/v1/admin/events'),
    staleTime: 30_000,
  })
  const [eventId, setEventIdState] = useState('')
  // Lazy init, not a mount effect: the auto-select effect below runs in the
  // same commit as the first render, so a separately-loaded persistedId would
  // still be '' there and a warm react-query cache would silently fall back
  // to the live/first event instead of the operator's persisted choice.
  const [persistedId, setPersistedId] = useState(() => loadPersistedEventId())
  // Date.now() of the last deliberate setEventId. The re-resolution effect
  // below refuses to override a selection that is newer than the events
  // fetch it can see, so Dashboard's create flow (onCreated fires before the
  // ['admin-events'] refetch lands) is never snapped away from.
  const [selectedAt, setSelectedAt] = useState(0)

  const events = eventsQ.data?.events ?? EMPTY_EVENTS

  useEffect(() => {
    if (events.length === 0) return
    // The selection is present in the list: nothing to resolve.
    if (eventId && events.some((e) => e.id === eventId)) return
    // The selection is newer than the fetched list (create-event window):
    // wait for the next fetch instead of snapping away from it.
    if (eventId && eventsQ.dataUpdatedAt <= selectedAt) return
    // No selection yet, or the selected event vanished from the list
    // (removed outside this browser): resolve persisted -> live -> first,
    // the same order the shell has always used, instead of pinning a dead id.
    const persisted = events.find((e) => e.id === persistedId)
    const live = events.find((e) => e.status === 'live')
    setEventIdState((persisted ?? live ?? events[0]).id)
  }, [events, eventId, persistedId, selectedAt, eventsQ.dataUpdatedAt])

  function setEventId(id: string) {
    setSelectedAt(Date.now())
    setEventIdState(id)
    // Keep the in-memory persisted choice in lockstep with localStorage so a
    // later re-resolution falls back to the latest deliberate pick, not the
    // mount-time one.
    setPersistedId(id)
    try {
      window.localStorage.setItem(SELECTED_EVENT_KEY, id)
    } catch {
      // storage unavailable: nothing to persist
    }
  }

  const value = useMemo<SelectedEventContextValue>(
    () => ({
      events,
      event: events.find((e) => e.id === eventId) ?? null,
      eventId,
      setEventId,
      isLoading: eventsQ.isLoading,
    }),
    [events, eventId, eventsQ.isLoading],
  )

  return <SelectedEventContext.Provider value={value}>{children}</SelectedEventContext.Provider>
}

export function useSelectedEvent(): SelectedEventContextValue {
  return useContext(SelectedEventContext)
}
