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

export interface PendingCreatedSelection {
  id: string
  /** Highest events-list request already started when the create response arrived. */
  afterRequestId: number
}

export type SelectionResolution =
  | { action: 'keep'; clearPending: boolean }
  | { action: 'hold' }
  | { action: 'set'; id: string }

/** Query errors are not evidence that the selected event disappeared. */
export function canResolveSelection(hasData: boolean, isError: boolean): boolean {
  return hasData && !isError
}

/** Pure selection decision so the create/refetch race is testable without React Query timing. */
export function resolveSelection(input: {
  events: AdminEvent[]
  eventId: string
  persistedId: string
  pending: PendingCreatedSelection | null
  dataRequestId: number
}): SelectionResolution {
  const { events, eventId, persistedId, pending, dataRequestId } = input
  if (events.length === 0) {
    // A create response can arrive before the refetch that includes the new
    // event. A request that started before that create cannot authoritatively
    // report an empty list, so hold the optimistic selection until a newer one.
    if (pending && dataRequestId <= pending.afterRequestId) return { action: 'hold' }
    // A definitive empty result means the selected event no longer exists.
    // Clear the stale selection so pages do not query a deleted event; keep an
    // already-empty selection untouched to avoid redundant writes.
    if (!eventId) return { action: 'keep', clearPending: false }
    return { action: 'set', id: '' }
  }

  if (eventId && events.some((event) => event.id === eventId)) {
    return { action: 'keep', clearPending: pending?.id === eventId }
  }

  // A request started before the create response cannot authoritatively say
  // the new event is absent, even if that request completes after the POST.
  if (eventId && pending?.id === eventId && dataRequestId <= pending.afterRequestId) {
    return { action: 'hold' }
  }

  const persisted = events.find((event) => event.id === persistedId)
  const live = events.find((event) => event.status === 'live')
  return { action: 'set', id: (persisted ?? live ?? events[0]).id }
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

const SelectedEventContext = createContext<SelectedEventContextValue | null>(null)
const EMPTY_EVENTS: AdminEvent[] = []

export function SelectedEventProvider({ children }: { children: ReactNode }) {
  // Completion timestamps cannot distinguish a stale pre-create response
  // from a newer request. Request ids are assigned when each traversal starts.
  const eventsRequestId = useRef(0)
  const eventsQ = useQuery({
    queryKey: ['admin-events'],
    queryFn: async () => {
      const requestId = ++eventsRequestId.current
      const events: AdminEvent[] = []
      const seenCursors = new Set<string>()
      let cursor: string | null = null

      do {
        const params = new URLSearchParams({ limit: '200' })
        if (cursor) {
          if (seenCursors.has(cursor)) throw new Error('The events endpoint repeated a pagination cursor.')
          seenCursors.add(cursor)
          params.set('cursor', cursor)
        }
        const page = await api<{ events: AdminEvent[]; next_cursor?: string | null }>(
          `/v1/admin/events?${params.toString()}`,
        )
        events.push(...page.events)
        cursor = page.next_cursor ?? null
      } while (cursor)

      return { events, requestId }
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

  // localStorage storage events are delivered to every other open tab. Mirror
  // the latest explicit picker change so those tabs cannot target another event.
  useEffect(() => {
    const syncSelection = (event: StorageEvent) => {
      if (event.key !== SELECTED_EVENT_KEY && event.key !== null) return
      const nextId = event.key === null ? '' : (event.newValue ?? '')
      setEventIdState(nextId)
      setPersistedId(nextId)
      setPendingCreated(nextId ? { id: nextId, afterRequestId: eventsRequestId.current } : null)
    }
    window.addEventListener('storage', syncSelection)
    return () => window.removeEventListener('storage', syncSelection)
  }, [])

  useEffect(() => {
    // A failed fetch is not evidence that the event disappeared. Keep the
    // current selection and let the shell expose a retryable error instead.
    if (!canResolveSelection(Boolean(eventsQ.data), eventsQ.isError) || !eventsQ.data) return

    const resolution = resolveSelection({
      events,
      eventId,
      persistedId,
      pending: pendingCreated,
      dataRequestId: eventsQ.data.requestId ?? 0,
    })
    if (resolution.action === 'keep') {
      if (resolution.clearPending) setPendingCreated(null)
      return
    }
    if (resolution.action === 'hold') return

    if (pendingCreated?.id === eventId) setPendingCreated(null)
    persistSelection(resolution.id)
  }, [events, eventId, persistedId, pendingCreated, eventsQ.data, eventsQ.isError, persistSelection])

  const value = useMemo<SelectedEventContextValue>(
    () => ({
      events,
      event: events.find((event) => event.id === eventId) ?? null,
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
  const value = useContext(SelectedEventContext)
  if (!value) throw new Error('useSelectedEvent must be used within a SelectedEventProvider.')
  return value
}
