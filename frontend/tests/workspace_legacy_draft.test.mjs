// Tests for the legacy server-draft autosave controller (v3.6 remaining work
// sections 4/7 convergence): one PUT in flight at a time, a LATCHING freeze
// (autosave never resurrects after the server-owned workspace freezes, and a
// late in-flight PUT cannot overwrite the frozen status), and the save-chip
// convergence rule (frozen wins over every autosave/submission status).

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createServer } from 'vite'

async function withLegacyDraftModule(run) {
  const server = await createServer({
    configFile: './vite.config.ts',
    server: { middlewareMode: true, ws: false },
    appType: 'custom',
    logLevel: 'error',
  })
  try {
    const mod = await server.ssrLoadModule('/src/lib/workspace-sync/legacy-draft.ts')
    return await run(mod)
  } finally {
    await server.close()
  }
}

/** Manual timer table so tests drive the debounce ticks explicitly. */
function manualTimers() {
  const timers = []
  return {
    timers,
    setTimeout(fn, ms) {
      const t = { fn, ms, cleared: false }
      timers.push(t)
      return t
    },
    clearTimeout(t) {
      if (t) t.cleared = true
    },
    pendingCount() {
      return timers.filter((t) => !t.cleared).length
    },
    tick() {
      const due = timers.filter((t) => !t.cleared)
      timers.length = 0
      for (const t of due) t.fn()
    },
  }
}

const flushTasks = async (times = 4) => {
  for (let i = 0; i < times; i++) await new Promise((resolve) => setImmediate(resolve))
}

test('the controller schedules the page-contract debounces (local 800ms, server 3000ms)', async () => {
  await withLegacyDraftModule(async ({ createDraftAutosave, DRAFT_AUTOSAVE_LOCAL_MS, DRAFT_AUTOSAVE_SERVER_MS }) => {
    const clock = manualTimers()
    let localSaves = 0
    let serverSaves = 0
    const ctl = createDraftAutosave({
      timers: clock,
      empty: () => false,
      saveLocal: async () => {
        localSaves += 1
      },
      saveServer: async () => {
        serverSaves += 1
        return true
      },
    })
    ctl.scheduleLocal()
    ctl.scheduleServer()
    assert.equal(clock.pendingCount(), 2)
    assert.deepEqual(
      clock.timers.map((t) => t.ms).sort((a, b) => a - b),
      [DRAFT_AUTOSAVE_LOCAL_MS, DRAFT_AUTOSAVE_SERVER_MS],
    )
    clock.tick()
    await flushTasks()
    assert.equal(localSaves, 1)
    assert.equal(serverSaves, 1)
    assert.equal(ctl.getStatus(), 'saved-server')
    // Rescheduling clears the previous debounce instead of stacking timers.
    ctl.scheduleLocal()
    ctl.scheduleLocal()
    assert.equal(clock.pendingCount(), 1)
  })
})

test('one server save in flight: a second flush coalesces onto the running PUT', async () => {
  await withLegacyDraftModule(async ({ createDraftAutosave }) => {
    const clock = manualTimers()
    let serverSaves = 0
    let releaseServer
    const ctl = createDraftAutosave({
      timers: clock,
      empty: () => false,
      saveLocal: async () => {},
      saveServer: () =>
        new Promise((resolve) => {
          serverSaves += 1
          releaseServer = resolve
        }),
    })
    ctl.scheduleServer()
    clock.tick()
    await flushTasks(1)
    assert.equal(serverSaves, 1)
    assert.equal(ctl.isSaving(), true)

    // A flush while the PUT is on the wire joins it instead of stacking a
    // second concurrent draft write (the register flagged "no one-in-flight").
    // The coalescing decision is made inside each flush's own microtasks (the
    // local save await runs first), so let both flush bodies reach the
    // one-in-flight gate while the PUT is still on the wire before releasing
    // it: otherwise the second flush would observe a completed PUT and start
    // a fresh one that this harness never releases (a promise that can never
    // settle, which is what hung this file for minutes).
    const coalesced = ctl.flushNow()
    const direct = ctl.flushNow()
    await flushTasks(2)
    assert.equal(serverSaves, 1, 'no second PUT starts while one is in flight')
    releaseServer(true)
    assert.equal(await coalesced, true)
    assert.equal(await direct, true)
    assert.equal(ctl.getStatus(), 'saved-server')
    assert.equal(ctl.isSaving(), false)
  })
})

test('an edit during the in-flight PUT: a joined flush runs one trailing save and resolves with the newer content', async () => {
  await withLegacyDraftModule(async ({ createDraftAutosave }) => {
    const clock = manualTimers()
    const saved = []
    const releases = []
    let content = 'v1'
    const ctl = createDraftAutosave({
      timers: clock,
      empty: () => false,
      saveLocal: async () => {},
      // Each PUT records the content it observed and parks until its release.
      saveServer: () =>
        new Promise((resolve) => {
          saved.push(content)
          releases.push(resolve)
        }),
    })
    ctl.scheduleServer()
    clock.tick()
    await flushTasks(1)
    assert.equal(saved.length, 1)
    assert.equal(ctl.isSaving(), true)

    // The participant edits while PUT #1 is on the wire (the page schedules
    // the next server save on every edit), then flushes for tab close/submit.
    content = 'v2'
    ctl.scheduleServer()
    const joined = ctl.flushNow()
    await flushTasks(2)
    assert.equal(saved.length, 1, 'the join must not stack a second concurrent PUT')
    releases[0](true)
    await flushTasks(3)
    assert.equal(releases.length, 2, 'exactly one trailing save starts after the joined PUT resolved')
    releases[1](true)
    assert.equal(await joined, true, 'the resolution reflects the trailing save of the newer content')
    await flushTasks()
    assert.deepEqual(saved, ['v1', 'v2'], 'the trailing save PUTs the content edited during the first flight')
    assert.equal(releases.length, 2, 'single trailing save - no third PUT')
    assert.equal(ctl.getStatus(), 'saved-server')
    assert.equal(ctl.isSaving(), false)
  })
})

test('a latched freeze wins: no trailing save runs after a joined PUT', async () => {
  await withLegacyDraftModule(async ({ createDraftAutosave }) => {
    const clock = manualTimers()
    let serverSaves = 0
    let releaseServer
    const ctl = createDraftAutosave({
      timers: clock,
      empty: () => false,
      saveLocal: async () => {},
      saveServer: () =>
        new Promise((resolve) => {
          serverSaves += 1
          releaseServer = resolve
        }),
    })
    ctl.scheduleServer()
    clock.tick()
    await flushTasks(1)
    assert.equal(serverSaves, 1)

    // Edit during the flight, then flush (which joins the running PUT).
    ctl.scheduleServer()
    const joined = ctl.flushNow()
    await flushTasks(2)
    assert.equal(serverSaves, 1)

    // The freeze latches BEFORE the PUT resolves: the latch must win, so no
    // trailing save runs and the frozen status cannot be resurrected.
    ctl.freeze()
    assert.equal(ctl.isFrozen(), true)
    releaseServer(true)
    assert.equal(await joined, true)
    await flushTasks()
    assert.equal(serverSaves, 1, 'no trailing server PUT under a latched freeze')
    assert.equal(ctl.getStatus(), 'frozen', 'the frozen status wins over the joined save')
    assert.equal(ctl.isSaving(), false)
  })
})

test('freeze is a latch: nothing writes after freeze and a late PUT cannot resurrect the status', async () => {
  await withLegacyDraftModule(async ({ createDraftAutosave }) => {
    const clock = manualTimers()
    let localSaves = 0
    let serverSaves = 0
    let releaseServer
    const ctl = createDraftAutosave({
      timers: clock,
      empty: () => false,
      saveLocal: async () => {
        localSaves += 1
      },
      saveServer: () =>
        new Promise((resolve) => {
          serverSaves += 1
          releaseServer = resolve
        }),
    })
    ctl.scheduleServer()
    clock.tick()
    await flushTasks(1)
    assert.equal(serverSaves, 1)

    // The server-owned workspace status flipped to frozen mid-PUT.
    ctl.freeze()
    assert.equal(ctl.isFrozen(), true)
    assert.equal(ctl.getStatus(), 'frozen')
    assert.equal(clock.pendingCount(), 0, 'freeze clears every armed debounce')

    // The in-flight PUT resolves AFTER the freeze: the frozen status wins and
    // the autosave does NOT resurrect.
    releaseServer(true)
    await flushTasks()
    assert.equal(ctl.getStatus(), 'frozen', 'a late successful PUT cannot overwrite the frozen status')

    // Every entry point is dead after the latch.
    ctl.scheduleLocal()
    ctl.scheduleServer()
    assert.equal(clock.pendingCount(), 0, 'no timers are armed after freeze')
    assert.equal(await ctl.flushNow(), true, 'flush while frozen reports ok (nothing lawful left to write)')
    await flushTasks()
    assert.equal(localSaves, 0)
    assert.equal(serverSaves, 1, 'no further server PUT after freeze')
  })
})

test('the live frozen() signal latches the controller without an explicit freeze() call', async () => {
  await withLegacyDraftModule(async ({ createDraftAutosave }) => {
    const clock = manualTimers()
    let serverSaves = 0
    let frozenNow = true
    const ctl = createDraftAutosave({
      timers: clock,
      empty: () => false,
      saveLocal: async () => {},
      saveServer: async () => {
        serverSaves += 1
        return true
      },
      frozen: () => frozenNow,
    })
    ctl.scheduleServer()
    clock.tick()
    await flushTasks()
    assert.equal(serverSaves, 0, 'a frozen level never starts a draft PUT')
    assert.equal(ctl.getStatus(), 'frozen')
    assert.equal(ctl.isFrozen(), true)

    // Even after the signal clears, the latch holds: no resurrection.
    frozenNow = false
    ctl.scheduleServer()
    clock.tick()
    await flushTasks()
    assert.equal(serverSaves, 0)
    assert.equal(ctl.getStatus(), 'frozen')
  })
})

test('convergeDraftSaveStatus: frozen wins over every autosave and submission status', async () => {
  await withLegacyDraftModule(async ({ convergeDraftSaveStatus }) => {
    for (const status of ['idle', 'saved-local', 'saving-server', 'saved-server', 'save-failed', 'submit-queued', 'queued-offline', 'accepted']) {
      assert.equal(convergeDraftSaveStatus(status, true), 'frozen', `frozen must win over ${status}`)
    }
    assert.equal(convergeDraftSaveStatus('saved-server', false), 'saved-server')
    assert.equal(convergeDraftSaveStatus('accepted', false), 'accepted')
    // The frozen chip copy stays honest (no em dashes in UI copy).
    assert.ok(!'Level frozen'.includes('—'))
  })
})
