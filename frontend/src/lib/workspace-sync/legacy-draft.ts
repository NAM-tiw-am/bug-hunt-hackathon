// Legacy server-draft autosave controller (v3.6 remaining work, sections 4/7:
// "remove the legacy parallel autosave/submission path or prove convergence").
//
// Why this controller exists: the versioned server draft
// (PUT /v1/levels/{n}/draft -> app.level_drafts) is SERVER-OWNED durability,
// not a parallel source of truth. The backend deadline auto-submit builds its
// payload from that table (backend/app/auto_submit.py `_auto_payload_for`
// reads app.level_drafts for the L1/2 flags and
// backend/app/level_submission.py `_compute_diff_from_draft` reads
// payload.files for the L3/4 computed diff), and Levels 1-2 are submitted
// ONLY through POST /v1/levels/{n}/submit (the workspace fence refuses
// level_no < 3: backend/app/workspace_submissions.py). So the draft sync
// stays; what had to converge is the client behavior around it:
//
//   - one save in flight at a time (the register flagged "no one-in-flight");
//     a flush requested while a PUT is running coalesces onto that promise,
//     and if content was edited while that PUT was on the wire (the page
//     schedules the next server save on every edit), exactly one trailing
//     save runs before the joined flush resolves, so the resolution reflects
//     the newer content - a latched freeze still wins and never writes;
//   - freeze is a LATCH: once the server-owned workspace status reports
//     frozen, no draft write is attempted again - the timers stop, an
//     in-flight PUT that resolves after the freeze cannot resurrect the
//     saved-server status, and nothing "resurrects" the autosave;
//   - the status vocabulary converges with the workspace lease/freeze states:
//     the frozen status wins over every autosave status, so the UI cannot
//     show "Saved to server" next to a frozen level banner.
//
// The submission path itself stays server-owned end to end (see
// LevelWorkspace.tsx): submissions are explicit, user-confirmed actions that
// go through POST /v1/levels/{n}/submit with an Idempotency-Key, and the
// offline outbox replays those SAME bytes under the SAME key, which the
// server deduplicates (REM-030 convergence).

export type DraftAutosaveStatus = 'idle' | 'saved-local' | 'saving-server' | 'saved-server' | 'save-failed' | 'frozen'

/** Debounced local (IndexedDB) save delay, unchanged from the page contract. */
export const DRAFT_AUTOSAVE_LOCAL_MS = 800
/** Debounced server draft PUT delay, unchanged from the page contract. */
export const DRAFT_AUTOSAVE_SERVER_MS = 3000

export interface DraftAutosaveTimers {
  setTimeout(fn: () => void, ms: number): unknown
  clearTimeout(handle: unknown): void
}

export interface DraftAutosaveOptions {
  timers?: DraftAutosaveTimers
  /** True when there is nothing worth persisting (no flags, no edited files). */
  empty: () => boolean
  /** Local durability write (IndexedDB). Failures are swallowed upstream. */
  saveLocal: () => Promise<void>
  /** Server draft PUT with version conflict handling; true = accepted. */
  saveServer: () => Promise<boolean>
  /**
   * Live freeze signal (the SERVER-owned workspace status): when true no
   * write is attempted. Combined with the latching freeze() below, so the
   * autosave cannot resurrect after freeze even if the signal flips back.
   */
  frozen?: () => boolean
  /** Status transitions the page mirrors into its save chip. */
  onStatus?: (status: DraftAutosaveStatus) => void
}

export interface DraftAutosaveController {
  /** Debounced local save (800 ms); no-op once frozen. */
  scheduleLocal(): void
  /** Debounced server save (3000 ms); no-op once frozen. */
  scheduleServer(): void
  /**
   * Flush immediately (tab close, hide, deadline, pre-submit): clears the
   * pending timers, saves locally, then PUTs the server draft. Resolves true
   * when the server state is current (accepted, or nothing to save, or
   * frozen - a frozen level has nothing lawful left to write). When the
   * flush joins a PUT that was already on the wire and content was edited
   * during that flight, one trailing save runs first so the resolution
   * reflects the newer content.
   */
  flushNow(): Promise<boolean>
  /** LATCHING freeze: stop every timer permanently and park the status. */
  freeze(): void
  /** True after freeze() ran (or a frozen() observation latched). */
  isFrozen(): boolean
  /** True while a server PUT is on the wire. */
  isSaving(): boolean
  getStatus(): DraftAutosaveStatus
}

function defaultTimers(): DraftAutosaveTimers {
  return {
    setTimeout: (fn, ms) => window.setTimeout(fn, ms),
    clearTimeout: (handle) => window.clearTimeout(handle as number),
  }
}

export function createDraftAutosave(options: DraftAutosaveOptions): DraftAutosaveController {
  const timers = options.timers ?? defaultTimers()
  const empty = options.empty
  const saveLocal = options.saveLocal
  const saveServer = options.saveServer
  const frozenSignal = options.frozen ?? (() => false)
  const onStatus = options.onStatus ?? (() => undefined)

  let status: DraftAutosaveStatus = 'idle'
  let localTimer: unknown = null
  let serverTimer: unknown = null
  /** One-in-flight: the running server save promise, if any. */
  let inFlight: Promise<boolean> | null = null
  /**
   * Set when a server save is requested while a PUT is on the wire (the page
   * schedules one on every edit): the joined save's result no longer reflects
   * the newer content, so exactly one trailing save runs before the joined
   * promise resolves.
   */
  let editedDuringFlight = false
  /** The freeze latch: once true, never resets for this controller's life. */
  let frozenLatched = false

  const setStatus = (next: DraftAutosaveStatus): void => {
    status = next
    onStatus(next)
  }

  const clearTimers = (): void => {
    if (localTimer !== null) {
      timers.clearTimeout(localTimer)
      localTimer = null
    }
    if (serverTimer !== null) {
      timers.clearTimeout(serverTimer)
      serverTimer = null
    }
  }

  const observeFreeze = (): boolean => {
    if (!frozenLatched && frozenSignal()) {
      frozenLatched = true
      clearTimers()
      setStatus('frozen')
    }
    return frozenLatched
  }

  /** The shared server-save body; enforces one-in-flight + the freeze latch. */
  const runServerSave = (): Promise<boolean> => {
    if (observeFreeze()) return Promise.resolve(true)
    if (inFlight !== null) {
      // A flush that joins a running PUT must not report "server state is
      // current" while content edited during that flight was never PUT: after
      // the joined PUT resolves, exactly one trailing save runs when the
      // content changed mid-flight. A latched freeze still wins (no write).
      return inFlight.then((ok) => {
        if (!editedDuringFlight || observeFreeze()) return ok
        editedDuringFlight = false
        return runServerSave()
      })
    }
    editedDuringFlight = false
    const run = (async () => {
      setStatus('saving-server')
      let ok = false
      try {
        ok = await saveServer()
      } catch {
        ok = false
      }
      inFlight = null
      // A save that resolves after the freeze must not resurrect the
      // saved-server status: frozen wins over every autosave status.
      if (frozenLatched || frozenSignal()) {
        frozenLatched = true
        if (status !== 'frozen') setStatus('frozen')
        return true
      }
      setStatus(ok ? 'saved-server' : 'save-failed')
      return ok
    })()
    inFlight = run
    return run
  }

  const runLocalSave = async (): Promise<void> => {
    if (observeFreeze()) return
    try {
      await saveLocal()
    } catch {
      // Local quota or unavailability: the server draft remains the source.
      return
    }
    if (observeFreeze()) return
    if (status === 'idle' || status === 'saved-local') setStatus('saved-local')
  }

  const flushNow = async (): Promise<boolean> => {
    clearTimers()
    if (observeFreeze()) return true
    if (!empty()) await runLocalSave()
    if (observeFreeze()) return true
    if (empty()) return true
    return runServerSave()
  }

  return {
    scheduleLocal(): void {
      if (observeFreeze()) return
      if (localTimer !== null) timers.clearTimeout(localTimer)
      localTimer = timers.setTimeout(() => {
        localTimer = null
        void runLocalSave()
      }, DRAFT_AUTOSAVE_LOCAL_MS)
    },
    scheduleServer(): void {
      if (observeFreeze()) return
      // An edit while a PUT is on the wire makes the joined save stale.
      if (inFlight !== null) editedDuringFlight = true
      if (serverTimer !== null) timers.clearTimeout(serverTimer)
      serverTimer = timers.setTimeout(() => {
        serverTimer = null
        void runServerSave()
      }, DRAFT_AUTOSAVE_SERVER_MS)
    },
    flushNow,
    freeze(): void {
      frozenLatched = true
      clearTimers()
      inFlight = null
      setStatus('frozen')
    },
    isFrozen(): boolean {
      return frozenLatched
    },
    isSaving(): boolean {
      return inFlight !== null
    },
    getStatus(): DraftAutosaveStatus {
      return status
    },
  }
}

/**
 * Save-chip convergence: the frozen status wins over every autosave status so
 * the header chip can never contradict the workspace freeze banner. Outside a
 * freeze the current status passes through unchanged. Generic so the page's
 * wider status union (submission states included) converges through the same
 * helper.
 */
export function convergeDraftSaveStatus<T extends string>(current: T, frozen: boolean): T {
  return (frozen ? 'frozen' : current) as T
}
