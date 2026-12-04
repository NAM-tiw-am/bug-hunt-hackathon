// Client-render tests for the shared admin SelectedEventProvider.
// These exercise the real queryFn, provider effects, localStorage writes,
// multiple consumers, retry UI, and request ordering against a stubbed HTTP seam.

import { test } from 'node:test'
import { startHarness, assert } from '../harness.mjs'
import { installFetchStub, uninstallFetchStub, makeQueryClient, mountPage, click, flush, win, React } from './setup.mjs'

const STORAGE_KEY = 'bhctf.admin.selectedEvent.v1'
const EVENT_A = { id: 'event-a', name: 'Event A', status: 'live' }
const EVENT_B = { id: 'event-b', name: 'Event B', status: 'draft' }
const EVENT_CREATED = { id: 'event-created', name: 'Created event', status: 'draft' }

function clearSelection() {
  win.localStorage.removeItem(STORAGE_KEY)
}

function deferred() {
  let resolve
  const promise = new Promise((r) => { resolve = r })
  return { promise, resolve }
}

async function waitFor(predicate, message) {
  for (let i = 0; i < 100; i++) {
    await flush()
    if (predicate()) return
  }
  assert.fail(message)
}

function makeProbe(useSelectedEvent) {
  return function Probe({ label }) {
    const selected = useSelectedEvent()
    return React.createElement('section', null,
      React.createElement('output', { id: `selected-${label}` }, selected.eventId || 'none'),
      React.createElement('button', { type: 'button', onClick: () => selected.setEventId(EVENT_B.id) }, 'Select event B'),
      React.createElement('button', { type: 'button', onClick: () => selected.selectCreatedEvent(EVENT_CREATED.id) }, 'Select created event'),
      React.createElement('button', { type: 'button', onClick: () => void selected.refetch() }, 'Refresh events'),
    )
  }
}

test('persisted event wins over the live-event default when it is present', async () => {
  const { load, stop } = await startHarness()
  clearSelection()
  win.localStorage.setItem(STORAGE_KEY, EVENT_B.id)
  const calls = installFetchStub([{ url: '/v1/admin/events', body: { events: [EVENT_A, EVENT_B] } }])
  try {
    const { SelectedEventProvider, useSelectedEvent } = await load('/src/admin/SelectedEvent.tsx')
    const PersistedProbe = () => {
      const selected = useSelectedEvent()
      return React.createElement('output', { id: 'selected-one' }, selected.eventId || 'none')
    }
    const page = await mountPage(React.createElement(SelectedEventProvider, null, React.createElement(PersistedProbe)), { queryClient: makeQueryClient() })
    try {
      await waitFor(() => page.$('#selected-one')?.textContent === EVENT_B.id, 'the persisted event id should be selected')
      assert.equal(page.$('#selected-one').textContent, EVENT_B.id)
      assert.equal(calls.length, 1, 'the provider performs one events-list request')
    } finally {
      await page.unmount()
    }
  } finally {
    uninstallFetchStub()
    clearSelection()
    await stop()
  }
})

test('a removed persisted id falls back to the live event, then to the first event when none is live', async () => {
  const { load, stop } = await startHarness()
  clearSelection()
  win.localStorage.setItem(STORAGE_KEY, 'removed-event')
  try {
    const { SelectedEventProvider, useSelectedEvent } = await load('/src/admin/SelectedEvent.tsx')
    const LiveProbe = () => {
      const selected = useSelectedEvent()
      return React.createElement('output', { id: 'selected-live' }, selected.eventId || 'none')
    }
    installFetchStub([{ url: '/v1/admin/events', body: { events: [EVENT_A, EVENT_B] } }])
    let page = await mountPage(React.createElement(SelectedEventProvider, null, React.createElement(LiveProbe)), { queryClient: makeQueryClient() })
    try {
      await waitFor(() => page.$('#selected-live')?.textContent === EVENT_A.id, 'the live event should win over the first event')
    } finally {
      await page.unmount()
    }

    clearSelection()
    uninstallFetchStub()
    installFetchStub([{ url: '/v1/admin/events', body: { events: [{ ...EVENT_A, status: 'draft' }, EVENT_B] } }])
    const FirstProbe = () => {
      const selected = useSelectedEvent()
      return React.createElement('output', { id: 'selected-first' }, selected.eventId || 'none')
    }
    page = await mountPage(React.createElement(SelectedEventProvider, null, React.createElement(FirstProbe)), { queryClient: makeQueryClient() })
    try {
      await waitFor(() => page.$('#selected-first')?.textContent === EVENT_A.id, 'the first event should be the final fallback')
    } finally {
      await page.unmount()
    }
  } finally {
    uninstallFetchStub()
    clearSelection()
    await stop()
  }
})

test('one event selection updates every context consumer and persists to localStorage', async () => {
  const { load, stop } = await startHarness()
  clearSelection()
  installFetchStub([{ url: '/v1/admin/events', body: { events: [EVENT_A, EVENT_B] } }])
  try {
    const { SelectedEventProvider, useSelectedEvent } = await load('/src/admin/SelectedEvent.tsx')
    const Probe = makeProbe(useSelectedEvent)
    const tree = React.createElement(SelectedEventProvider, null, React.createElement(React.Fragment, null,
      React.createElement(Probe, { label: 'left' }),
      React.createElement(Probe, { label: 'right' }),
    ))
    const page = await mountPage(tree, { queryClient: makeQueryClient() })
    try {
      await waitFor(() => page.$('#selected-left')?.textContent === EVENT_A.id, 'the provider should default to the live event')
      await click(page.$$('button').find((button) => button.textContent === 'Select event B'))
      assert.equal(page.$('#selected-left').textContent, EVENT_B.id)
      assert.equal(page.$('#selected-right').textContent, EVENT_B.id, 'all pages observe the same selected event')
      assert.equal(win.localStorage.getItem(STORAGE_KEY), EVENT_B.id, 'the deliberate selection persists')
    } finally {
      await page.unmount()
    }
  } finally {
    uninstallFetchStub()
    clearSelection()
    await stop()
  }
})

test('a successful refresh that removes the selected event resolves to a valid fallback', async () => {
  const { load, stop } = await startHarness()
  clearSelection()
  let request = 0
  installFetchStub([{ url: '/v1/admin/events', body: () => {
    request += 1
    return { events: request === 1 ? [EVENT_A, EVENT_B] : [EVENT_A] }
  } }])
  try {
    const { SelectedEventProvider, useSelectedEvent } = await load('/src/admin/SelectedEvent.tsx')
    const Probe = makeProbe(useSelectedEvent)
    const CurrentProbe = () => {
      const selected = useSelectedEvent()
      return React.createElement('output', { id: 'selected-current' }, selected.eventId || 'none')
    }
    const tree = React.createElement(SelectedEventProvider, null, React.createElement(React.Fragment, null,
      React.createElement(Probe, { label: 'controller' }),
      React.createElement(CurrentProbe),
    ))
    const page = await mountPage(tree, { queryClient: makeQueryClient() })
    try {
      await waitFor(() => page.$('#selected-current')?.textContent === EVENT_A.id, 'the provider should default to the live event')
      await click(page.$$('button').find((button) => button.textContent === 'Select event B'))
      assert.equal(page.$('#selected-current').textContent, EVENT_B.id)
      await click(page.$$('button').find((button) => button.textContent === 'Refresh events'))
      await waitFor(() => page.$('#selected-current')?.textContent === EVENT_A.id, 'a removed selection should resolve to the remaining live/first event')
      assert.equal(win.localStorage.getItem(STORAGE_KEY), EVENT_A.id, 'the recovered selection is persisted')
      assert.equal(request, 2, 'the manual refresh performs a second list request')
    } finally {
      await page.unmount()
    }
  } finally {
    uninstallFetchStub()
    clearSelection()
    await stop()
  }
})

test('a failed events query has a visible Retry action and recovers without a reload', async () => {
  const { load, stop } = await startHarness()
  clearSelection()
  const eventsRoute = {
    url: '/v1/admin/events',
    status: 503,
    body: { error: { code: 'SERVICE_UNAVAILABLE', message: 'The event list is temporarily unavailable.', request_id: 'events-503', details: {} } },
  }
  const calls = installFetchStub([eventsRoute])
  try {
    const { SelectedEventProvider, SelectedEventErrorBanner, useSelectedEvent } = await load('/src/admin/SelectedEvent.tsx')
    const StatusProbe = () => {
      const selected = useSelectedEvent()
      return React.createElement('output', { id: 'error-state' }, selected.isError ? 'error' : selected.isLoading ? 'loading' : 'ready')
    }
    const page = await mountPage(
      React.createElement(SelectedEventProvider, null, React.createElement(React.Fragment, null,
        React.createElement(SelectedEventErrorBanner),
        React.createElement(StatusProbe),
      )),
      { queryClient: makeQueryClient() },
    )
    try {
      await waitFor(() => page.text().includes('Could not load events'), 'the shared error component should render after the initial query fails')
      assert.equal(page.$('#error-state').textContent, 'error')
      assert.ok(page.text().includes('The event list is temporarily unavailable.'), 'the provider error is visible')
      eventsRoute.status = 200
      eventsRoute.body = { events: [EVENT_A] }
      await click(page.$$('button').find((button) => button.textContent === 'Retry'))
      await waitFor(() => page.$('#error-state')?.textContent === 'ready', 'retry should clear the error state after success')
      assert.equal(page.$$('button').some((button) => button.textContent === 'Retry'), false, 'the retry banner clears after recovery')
      assert.equal(calls.length, 2, 'the retry makes a second request')
    } finally {
      await page.unmount()
    }
  } finally {
    uninstallFetchStub()
    clearSelection()
    await stop()
  }
})

test('a pre-create in-flight response cannot override a newly created event selection', async () => {
  const { load, stop } = await startHarness()
  clearSelection()
  let resolveFirst
  const first = new Promise((resolve) => { resolveFirst = resolve })
  let request = 0
  let firstCompleted = false
  const calls = installFetchStub([{ url: '/v1/admin/events', body: () => {
    request += 1
    if (request === 1) return first.then((value) => { firstCompleted = true; return value })
    return { events: [EVENT_A, EVENT_CREATED] }
  } }])
  try {
    const { SelectedEventProvider, useSelectedEvent } = await load('/src/admin/SelectedEvent.tsx')
    const CreatedProbe = () => {
      const selected = useSelectedEvent()
      return React.createElement('div', null,
        React.createElement('output', { id: 'created-selection' }, selected.eventId || 'none'),
        React.createElement('button', { type: 'button', onClick: () => selected.selectCreatedEvent(EVENT_CREATED.id) }, 'Select created event'),
        React.createElement('button', { type: 'button', onClick: () => void selected.refetch() }, 'Refresh events'),
      )
    }
    const page = await mountPage(React.createElement(SelectedEventProvider, null, React.createElement(CreatedProbe)), { queryClient: makeQueryClient() })
    try {
      await waitFor(() => calls.length === 1, 'the initial events request should be in flight')
      await click(page.$$('button').find((button) => button.textContent === 'Select created event'))
      assert.equal(page.$('#created-selection').textContent, EVENT_CREATED.id, 'the POST response selects the new id immediately')
      resolveFirst({ events: [EVENT_A] })
      await waitFor(() => firstCompleted, 'the pre-create request should complete')
      await flush()
      assert.equal(page.$('#created-selection').textContent, EVENT_CREATED.id, 'the stale list response must not roll selection back')
      await click(page.$$('button').find((button) => button.textContent === 'Refresh events'))
      await waitFor(() => request === 2 && page.$('#created-selection')?.textContent === EVENT_CREATED.id, 'a post-create list response should confirm the created id')
    } finally {
      await page.unmount()
    }
  } finally {
    uninstallFetchStub()
    clearSelection()
    await stop()
  }
})
