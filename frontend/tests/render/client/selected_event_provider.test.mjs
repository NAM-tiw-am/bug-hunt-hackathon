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
  // PR #72 fix (merge-audit round): the old loop bounded waiting to 100
  // act() flushes - microtask work only. act() never yields to the macrotask
  // queue, so any transition scheduled through a timer (React Query retry
  // backoff, fetch-stub scheduling) could starve the loop under load, which
  // is exactly the non-deterministic failure both main and this branch
  // showed (0-5 of 15 tests failing per run, a different set each time).
  // The budget is wall-clock with a timer yield each round, so scheduled
  // timers advance while the predicate is still checked between microtask
  // flushes.
  const deadline = Date.now() + 4000
  while (Date.now() < deadline) {
    await flush()
    if (predicate()) return
    await new Promise((r) => setTimeout(r, 5))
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
  const calls = installFetchStub([{ url: '/v1/admin/events?limit=200', body: { events: [EVENT_A, EVENT_B] } }])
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
    installFetchStub([{ url: '/v1/admin/events?limit=200', body: { events: [EVENT_A, EVENT_B] } }])
    let page = await mountPage(React.createElement(SelectedEventProvider, null, React.createElement(LiveProbe)), { queryClient: makeQueryClient() })
    try {
      await waitFor(() => page.$('#selected-live')?.textContent === EVENT_A.id, 'the live event should win over the first event')
    } finally {
      await page.unmount()
    }

    clearSelection()
    uninstallFetchStub()
    installFetchStub([{ url: '/v1/admin/events?limit=200', body: { events: [{ ...EVENT_A, status: 'draft' }, EVENT_B] } }])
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
  installFetchStub([{ url: '/v1/admin/events?limit=200', body: { events: [EVENT_A, EVENT_B] } }])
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
  installFetchStub([{ url: '/v1/admin/events?limit=200', body: () => {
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
    url: '/v1/admin/events?limit=200',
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
  const calls = installFetchStub([{ url: '/v1/admin/events?limit=200', body: () => {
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


test('resolveSelection directly covers the create-race decision and <= boundary', async () => {
  const { load, stop } = await startHarness()
  try {
    const { resolveSelection, canResolveSelection } = await load('/src/admin/SelectedEvent.tsx')
    const pending = { id: EVENT_CREATED.id, afterRequestId: 4 }
    assert.deepEqual(resolveSelection({ events: [EVENT_A], eventId: EVENT_CREATED.id, persistedId: EVENT_CREATED.id, pending, dataRequestId: 4 }), { action: 'hold' })
    assert.deepEqual(resolveSelection({ events: [EVENT_A], eventId: EVENT_CREATED.id, persistedId: EVENT_CREATED.id, pending, dataRequestId: 3 }), { action: 'hold' })
    assert.deepEqual(resolveSelection({ events: [EVENT_A, EVENT_CREATED], eventId: EVENT_CREATED.id, persistedId: EVENT_CREATED.id, pending, dataRequestId: 5 }), { action: 'keep', clearPending: true })
    assert.deepEqual(resolveSelection({ events: [EVENT_A, EVENT_B], eventId: EVENT_CREATED.id, persistedId: EVENT_CREATED.id, pending, dataRequestId: 5 }), { action: 'set', id: EVENT_A.id })
    assert.deepEqual(resolveSelection({ events: [EVENT_A, EVENT_B], eventId: 'removed', persistedId: EVENT_B.id, pending: null, dataRequestId: 6 }), { action: 'set', id: EVENT_B.id })
    assert.deepEqual(resolveSelection({ events: [EVENT_A, EVENT_B], eventId: 'removed', persistedId: 'removed-too', pending: null, dataRequestId: 6 }), { action: 'set', id: EVENT_A.id })
    assert.deepEqual(resolveSelection({ events: [{ ...EVENT_A, status: 'draft' }, EVENT_B], eventId: 'removed', persistedId: 'removed-too', pending: null, dataRequestId: 6 }), { action: 'set', id: EVENT_A.id })
    assert.equal(canResolveSelection(true, false), true)
    assert.equal(canResolveSelection(true, true), false, 'a query error must not trigger fallback resolution')
  } finally {
    await stop()
  }
})

test('resolveSelection clears a stale selection on a definitive empty result but holds during a create race', async () => {
  const { load, stop } = await startHarness()
  try {
    const { resolveSelection } = await load('/src/admin/SelectedEvent.tsx')
    // A successful fetch that returns no events means the selection is gone.
    assert.deepEqual(
      resolveSelection({ events: [], eventId: EVENT_A.id, persistedId: EVENT_A.id, pending: null, dataRequestId: 6 }),
      { action: 'set', id: '' },
    )
    // An already-empty selection stays untouched (no redundant write).
    assert.deepEqual(
      resolveSelection({ events: [], eventId: '', persistedId: '', pending: null, dataRequestId: 6 }),
      { action: 'keep', clearPending: false },
    )
    // A create whose refetch has not landed yet must not be cleared by a stale
    // pre-create empty response (request started at or before the create).
    const pending = { id: EVENT_CREATED.id, afterRequestId: 4 }
    assert.deepEqual(
      resolveSelection({ events: [], eventId: EVENT_CREATED.id, persistedId: EVENT_CREATED.id, pending, dataRequestId: 4 }),
      { action: 'hold' },
    )
    // Once a post-create request has completed and still shows no events, the
    // created event is genuinely absent, so the stale selection is cleared.
    assert.deepEqual(
      resolveSelection({ events: [], eventId: EVENT_CREATED.id, persistedId: EVENT_CREATED.id, pending, dataRequestId: 5 }),
      { action: 'set', id: '' },
    )
  } finally {
    await stop()
  }
})

test('a successful empty events response clears a persisted selection without showing an error', async () => {
  const { load, stop } = await startHarness()
  clearSelection()
  const route = {
    url: '/v1/admin/events?limit=200',
    status: 200,
    body: { events: [EVENT_A], next_cursor: null },
  }
  installFetchStub([route])
  try {
    const { SelectedEventProvider, SelectedEventErrorBanner, useSelectedEvent } = await load('/src/admin/SelectedEvent.tsx')
    const Probe = () => {
      const selected = useSelectedEvent()
      return React.createElement('div', null,
        React.createElement('output', { id: 'selected-empty' }, selected.eventId || 'none'),
        React.createElement('button', { type: 'button', onClick: () => void selected.refetch() }, 'Refresh events'),
      )
    }
    const page = await mountPage(React.createElement(SelectedEventProvider, null, React.createElement(React.Fragment, null,
      React.createElement(SelectedEventErrorBanner),
      React.createElement(Probe),
    )), { queryClient: makeQueryClient() })
    try {
      // First load selects the only event and persists it.
      await waitFor(() => page.$('#selected-empty')?.textContent === EVENT_A.id, 'the only event should be selected')
      assert.equal(win.localStorage.getItem(STORAGE_KEY), EVENT_A.id, 'the selection persists')
      // The event is then deleted server-side; a refresh returns an empty list.
      route.body = { events: [], next_cursor: null }
      const refresh = page.$$('button').find((button) => button.textContent === 'Refresh events')
      await click(refresh)
      await waitFor(() => page.$('#selected-empty')?.textContent === 'none', 'the stale selection should reset to none')
      assert.equal(win.localStorage.getItem(STORAGE_KEY), '', 'the cleared selection is persisted as empty')
      assert.ok(!page.text().includes('Could not load events'), 'an empty list is not an error and shows no retry banner')
    } finally {
      await page.unmount()
    }
  } finally {
    uninstallFetchStub()
    clearSelection()
    await stop()
  }
})

test('a failed refresh preserves a cross-tab selection absent from cached events and shows Retry', async () => {
  const { load, stop } = await startHarness()
  clearSelection()
  const route = {
    url: '/v1/admin/events?limit=200',
    status: 200,
    body: { events: [EVENT_A], next_cursor: null },
  }
  installFetchStub([route])
  try {
    const { SelectedEventProvider, SelectedEventErrorBanner, useSelectedEvent } = await load('/src/admin/SelectedEvent.tsx')
    const Probe = () => {
      const selected = useSelectedEvent()
      return React.createElement('div', null,
        React.createElement('output', { id: 'guard-selection' }, selected.eventId || 'none'),
        React.createElement('button', { type: 'button', onClick: () => {
          const event = new win.Event('storage')
          Object.defineProperties(event, { key: { value: STORAGE_KEY }, newValue: { value: EVENT_B.id } })
          win.dispatchEvent(event)
        } }, 'Select from other tab'),
        React.createElement('button', { type: 'button', onClick: () => void selected.refetch() }, 'Refresh events'),
      )
    }
    const page = await mountPage(React.createElement(SelectedEventProvider, null, React.createElement(React.Fragment, null,
      React.createElement(SelectedEventErrorBanner), React.createElement(Probe),
    )), { queryClient: makeQueryClient() })
    try {
      await waitFor(() => page.$('#guard-selection')?.textContent === EVENT_A.id, 'initial list should select A')
      win.localStorage.setItem(STORAGE_KEY, EVENT_B.id)
      await click(page.$$('button').find((button) => button.textContent === 'Select from other tab'))
      await flush()
      assert.equal(page.$('#guard-selection').textContent, EVENT_B.id)
      route.status = 503
      route.body = { error: { code: 'SERVICE_UNAVAILABLE', message: 'Events are temporarily unavailable.', request_id: 'events-fail', details: {} } }
      await click(page.$$('button').find((button) => button.textContent === 'Refresh events'))
      await waitFor(() => page.text().includes('Could not load events'), 'failed refresh should render the retry banner')
      assert.equal(page.$('#guard-selection').textContent, EVENT_B.id, 'a failed refresh is not evidence that B disappeared')
      assert.ok(page.$$('button').some((button) => button.textContent === 'Retry'))
    } finally {
      await page.unmount()
    }
  } finally {
    uninstallFetchStub()
    clearSelection()
    await stop()
  }
})

test('useSelectedEvent throws outside its provider instead of returning no-op handlers', async () => {
  const { load, stop } = await startHarness()
  try {
    const { useSelectedEvent } = await load('/src/admin/SelectedEvent.tsx')
    const { renderToString } = await import('react-dom/server')
    function OrphanConsumer() {
      useSelectedEvent()
      return React.createElement('span', null, 'should not render')
    }
    assert.throws(() => renderToString(React.createElement(OrphanConsumer)), /useSelectedEvent must be used within a SelectedEventProvider/)
  } finally {
    await stop()
  }
})

test('a selection written by another admin tab is mirrored through the storage event', async () => {
  const { load, stop } = await startHarness()
  clearSelection()
  installFetchStub([{ url: '/v1/admin/events?limit=200', body: { events: [EVENT_A, EVENT_B], next_cursor: null } }])
  try {
    const { SelectedEventProvider, useSelectedEvent } = await load('/src/admin/SelectedEvent.tsx')
    const Probe = () => {
      const selected = useSelectedEvent()
      return React.createElement('output', { id: 'cross-tab-selection' }, selected.eventId || 'none')
    }
    const page = await mountPage(React.createElement(SelectedEventProvider, null, React.createElement(Probe)), { queryClient: makeQueryClient() })
    try {
      await waitFor(() => page.$('#cross-tab-selection')?.textContent === EVENT_A.id, 'initial selection should resolve')
      win.localStorage.setItem(STORAGE_KEY, EVENT_B.id)
      const event = new win.Event('storage')
      Object.defineProperties(event, { key: { value: STORAGE_KEY }, newValue: { value: EVENT_B.id } })
      win.dispatchEvent(event)
      await flush()
      assert.equal(page.$('#cross-tab-selection').textContent, EVENT_B.id)
    } finally {
      await page.unmount()
    }
  } finally {
    uninstallFetchStub()
    clearSelection()
    await stop()
  }
})

test('the events provider follows next_cursor instead of stopping after the first page', async () => {
  const { load, stop } = await startHarness()
  clearSelection()
  win.localStorage.setItem(STORAGE_KEY, EVENT_B.id)
  const cursor = '2026-12-03T00:00:00+00:00 11111111-1111-4111-8111-111111111111'
  const cursorUrl = new URLSearchParams({ limit: '200', cursor }).toString()
  const calls = installFetchStub([
    { url: '/v1/admin/events?limit=200', body: { events: [EVENT_A], next_cursor: cursor } },
    { url: '/v1/admin/events?' + cursorUrl, body: { events: [EVENT_B], next_cursor: null } },
  ])
  try {
    const { SelectedEventProvider, useSelectedEvent } = await load('/src/admin/SelectedEvent.tsx')
    const Probe = () => {
      const selected = useSelectedEvent()
      return React.createElement('output', { id: 'paged-selection' }, selected.eventId || 'none')
    }
    const page = await mountPage(React.createElement(SelectedEventProvider, null, React.createElement(Probe)), { queryClient: makeQueryClient() })
    try {
      await waitFor(() => page.$('#paged-selection')?.textContent === EVENT_B.id, 'persisted event on second page should be selected')
      assert.equal(calls.length, 2)
      assert.equal(calls[1].url, '/v1/admin/events?' + cursorUrl)
    } finally {
      await page.unmount()
    }
  } finally {
    uninstallFetchStub()
    clearSelection()
    await stop()
  }
})

test('create-event sequencing awaits cancellation before selecting and invalidating', async () => {
  const { load, stop } = await startHarness()
  try {
    const { refreshEventsAfterCreate } = await load('/src/admin/helpers.ts')
    let finishCancellation
    const cancellation = new Promise((resolve) => { finishCancellation = resolve })
    const order = []
    const run = refreshEventsAfterCreate(
      () => { order.push('cancel:start'); return cancellation.then(() => { order.push('cancel:done') }) },
      (id) => order.push('select:' + id),
      async () => { order.push('invalidate') },
      EVENT_CREATED.id,
    )
    assert.deepEqual(order, ['cancel:start'])
    finishCancellation()
    await run
    assert.deepEqual(order, ['cancel:start', 'cancel:done', 'select:' + EVENT_CREATED.id, 'invalidate'])
  } finally {
    await stop()
  }
})

test('the related malpractice audit query fetches every action prefix from the server and merges by sequence', async () => {
  const { load, stop } = await startHarness()
  const makeEntry = (seq, action) => ({ seq, ts: '2026-12-04T08:00:00Z', actor_role: 'admin', action, entity_type: 'incident', entity_id: '11111111-1111-4111-8111-111111111111' })
  const calls = installFetchStub([
    { url: '/v1/admin/audit?limit=100&action_prefix=incident.', body: { entries: [makeEntry(8, 'incident.opened')], total: 45 } },
    { url: '/v1/admin/audit?limit=100&action_prefix=malpractice.', body: { entries: [makeEntry(9, 'malpractice.penalty_applied')], total: 120 } },
    { url: '/v1/admin/audit?limit=100&action_prefix=scoring.', body: { entries: [makeEntry(7, 'scoring.adjustment_applied')], total: 55 } },
  ])
  try {
    const { IncidentAuditSection } = await load('/src/pages/admin/Malpractice.tsx')
    const page = await mountPage(React.createElement(IncidentAuditSection), { queryClient: makeQueryClient() })
    try {
      await waitFor(() => page.text().includes('scoring.adjustment_applied'), 'prefix responses should render')
      assert.equal(calls.length, 3)
      const rendered = page.text()
      assert.ok(rendered.indexOf('malpractice.penalty_applied') < rendered.indexOf('incident.opened'))
      assert.ok(rendered.indexOf('incident.opened') < rendered.indexOf('scoring.adjustment_applied'))
      assert.ok(rendered.includes('up to 100 per action prefix'))
    } finally {
      await page.unmount()
    }
  } finally {
    uninstallFetchStub()
    await stop()
  }
})
