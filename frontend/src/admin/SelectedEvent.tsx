import { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react'
import type { ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api } from '../lib/api'
import type { AdminEvent } from '../lib/types'

// F2 review fix: one shared selected event for the shell and the pages that
// surface an event selector, so the header chip and the open-incident badge
// always reflect the event the organizer is actually working on (not "the
// first seeded event". The choice persists per browser and defaults to the
// persisted id, then the live event, then the seeded first event. Pages that
// still read events[0] directly keep their previous behaviour and can adopt
// this context incrementally.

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
  /** The events query error, so a page can surface a retry path on an outage. */
  error: Error | null
  /** Refetch the events list (paired with `error` for the retry control). */
  refetch: () => void
}

const SelectedEventContext = createContext<SelectedEventContextValue>({
  events: [],
  event: null,
  eventId: '',
  setEventId: () => {},
  isLoading: false,
  error: null,
  refetch: () => {},
})

export function SelectedEventProvider({ children }: { children: ReactNode }) {
  const eventsQ = useQuery({
    queryKey: ['admin-events'],
    queryFn: () => api<{ events: AdminEvent[] }>('/v1/admin/events'),
    staleTime: 30_000,
  })
  const [eventId, setEventIdState] = useState('')
  const [persistedId, setPersistedId] = useState('')

  useEffect(() => {
    setPersistedId(loadPersistedEventId())
  }, [])

  const events = eventsQ.data?.events ?? []

  useEffect(() => {
    if (eventId || events.length === 0) return
    const persisted = events.find((e) => e.id === persistedId)
    const live = events.find((e) => e.status === 'live')
    setEventIdState((persisted ?? live ?? events[0]).id)
  }, [events, eventId, persistedId])

  const setEventId = useCallback((id: string) => {
    setEventIdState(id)
    try {
      window.localStorage.setItem(SELECTED_EVENT_KEY, id)
    } catch {
      // storage unavailable: nothing to persist
    }
  }, [])

  const value = useMemo<SelectedEventContextValue>(
    () => ({
      events,
      event: events.find((e) => e.id === eventId) ?? null,
      eventId,
      setEventId,
      isLoading: eventsQ.isLoading,
      error: eventsQ.error,
      refetch: eventsQ.refetch,
    }),
    [events, eventId, eventsQ.isLoading, eventsQ.error, eventsQ.refetch, setEventId],
  )

  return <SelectedEventContext.Provider value={value}>{children}</SelectedEventContext.Provider>
}

export function useSelectedEvent(): SelectedEventContextValue {
  return useContext(SelectedEventContext)
}
