import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api } from '../lib/api'
import type { AdminEvent } from '../lib/types'
import { ErrorBanner } from '../ui/components'

const SELECTED_EVENT_KEY = 'bhctf.admin.selectedEvent.v1'

function loadPersistedEventId(): string {
  try {
    return window.localStorage.getItem(SELECTED_EVENT_KEY) ?? ''
  } catch {
    return ''
  }
}

interface PendingCreatedSelection {
  id: string
  /** Highest events-list request already started when the create response arrived. */
  afterRequestId: number
}

interface SelectedEventContextValue {
  events: AdminEvent[]
  event: AdminEvent | null
  eventId: string
  setEventId: (id: string) => void
  selectCreatedEvent: (id: string) => void
  isLoading: boolean
  isError: boolean
  error: unknown
  refetch: () => Promise<unknown>
}

const SelectedEventContext = createContext<SelectedEventContextValue>({
  events: [],
  event: null,
  eventId: '',
  setEventId: () => {},
  selectCreatedEvent: () => {},
  isLoading: false,
  isError: false,
  error: null,
  refetch: async () => undefined,
})

const EMPTY_EVENTS: AdminEvent[] = []

export function SelectedEventProvider({ children }: { children: ReactNode }) {
  // Track request start order. Completion timestamps cannot distinguish a
  // stale pre-create response that happens to finish after the create POST.
  const eventsRequestId = useRef(0)
  const eventsQ = useQuery({
    queryKey: ['admin-events'],
    queryFn: async () => {
      const requestId = ++eventsRequestId.current
      const result = await api<{ events: AdminEvent[] }>('/v1/admin/events')
      return { ...result, requestId }
    },
    staleTime: 30_000,
  })
  const [eventId, setEventIdState] = useState('')
  const [persistedId, setPersistedId] = useState(() => loadPersistedEventId())
  const [pendingCreated, setPendingCreated] = useState<PendingCreatedSelection | null>(null)
  const events = eventsQ.data?.events ?? EMPTY_EVENTS

  const persistSelection = useCallback((id: string) => {
    setEventIdState(id)
    setPersistedId(id)
    try {
      window.localStorage.setItem(SELECTED_EVENT_KEY, id)
    } catch {
      // storage unavailable: the selection remains in-memory for this session
    }
  }, [])

  const setEventId = useCallback((id: string) => {
    setPendingCreated(null)
    persistSelection(id)
  }, [persistSelection])

  const selectCreatedEvent = useCallback((id: string) => {
    setPendingCreated({ id, afterRequestId: eventsRequestId.current })
    persistSelection(id)
  }, [persistSelection])

  useEffect(() => {
    // A failed fetch is not evidence that the event disappeared. Keep the
    // current selection and let the shell expose a retryable error instead.
    if (!eventsQ.data || eventsQ.isError || events.length === 0) return

    if (eventId && events.some((e) => e.id === eventId)) {
      if (pendingCreated?.id === eventId) setPendingCreated(null)
      return
    }

    // Hold the create response's id until a list request started afterwards
    // has completed. Older in-flight data must not roll the selection back.
    if (eventId && pendingCreated?.id === eventId) {
      if ((eventsQ.data.requestId ?? 0) <= pendingCreated.afterRequestId) return
      setPendingCreated(null)
    }

    // No selection yet, or a selected event vanished from a successful list
    // refresh. Resolve persisted -> live -> first rather than pinning a dead id.
    const persisted = events.find((e) => e.id === persistedId)
    const live = events.find((e) => e.status === 'live')
    persistSelection((persisted ?? live ?? events[0]).id)
  }, [events, eventId, persistedId, pendingCreated, eventsQ.data, eventsQ.isError, persistSelection])

  const value = useMemo<SelectedEventContextValue>(
    () => ({
      events,
      event: events.find((e) => e.id === eventId) ?? null,
      eventId,
      setEventId,
      selectCreatedEvent,
      isLoading: eventsQ.isLoading,
      isError: eventsQ.isError,
      error: eventsQ.error,
      refetch: eventsQ.refetch,
    }),
    [events, eventId, setEventId, selectCreatedEvent, eventsQ.isLoading, eventsQ.isError, eventsQ.error, eventsQ.refetch],
  )

  return <SelectedEventContext.Provider value={value}>{children}</SelectedEventContext.Provider>
}

/** Shared error surface used once in the admin shell rather than duplicated on every page. */
export function SelectedEventErrorBanner() {
  const { isError, error, refetch } = useSelectedEvent()
  if (!isError) return null
  return <ErrorBanner error={error} title="Could not load events" onRetry={() => void refetch()} />
}

export function useSelectedEvent(): SelectedEventContextValue {
  return useContext(SelectedEventContext)
}
