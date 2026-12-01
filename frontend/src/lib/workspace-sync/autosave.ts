// Workspace autosave engine (v3.6 write protocol, sections 6.3 / 6.4 / 6.6).
//
// Transport-agnostic, dependency-free state machine. The React layer binds it
// to IndexedDB and the API client; tests drive it with fake timers and a fake
// sender. Invariants encoded here:
//   - Debounce: 1.5 s idle after the last edit, 5 s maximum interval from the
//     first unsent change (continuous typing cannot starve the server path).
//   - At most ONE change in flight; new edits during flight queue as pending.
//   - Every change carries a UUID client_change_id generated when it is first
//     sent; a LOST RESPONSE retries with the SAME id (the server's unique key
//     returns the original receipt and never appends twice). A deliberate
//     overwrite choice after REVISION_CONFLICT is a NEW change id.
//   - Sealed attempts: once an attempt is parked (response lost) or replayed
//     from the durable store, its id keeps its ORIGINAL bytes. Concurrent
//     edits mint NEW queued changes; the same id is never reused with
//     different bytes (that pair is a guaranteed IDEMPOTENCY_CONFLICT).
//   - Network failures retry with jittered exponential backoff (1.5 s base,
//     x2, 30 s cap) and stop after MAX_NETWORK_RETRY_ATTEMPTS consecutive
//     failures; the engine then parks in the error phase with the last error
//     surfaced. flushNow() restarts the budget on an explicit user save.
//   - STABLE rejections (lease expired/forbidden, closed level, replay-dead
//     idempotency pair) never hot-retry: the attempt parks and the engine
//     waits for lease re-authorization (resumeParked) or a user action.
//   - Full-document revisions: each attempt serializes the complete file map;
//     change_bytes/change_hash describe the whole map, never a delta.
//   - The durable pending record mirrors the WHOLE queue at every enqueue or
//     mutation (MINOR 7), so a crash cannot lose changes queued behind an
//     in-flight head; a receipt clears its own change from the record while
//     the receipt itself is kept for the mount consult (MAJOR B): a reload
//     never replays an already-acked change, and a replayed original receipt
//     never regresses the base revision.
//   - The client marks a change server-saved ONLY after the matching receipt.
//   - REVISION_CONFLICT halts autosave and surfaces exactly two explicit
//     choices ("take server" / "overwrite with mine"); no automatic merge.
//   - Offline: edits keep accumulating locally and are labeled local-only;
//     reconnect replays pending changes with refreshed base_revision values
//     under the same idempotency keys.
//   - The client obeys the 32 KiB normal-change admission (6.6); a larger
//     full document is flagged as a recovery-window event, not silently sent.

export type FileMap = Record<string, string>

export interface ChangeAttempt {
  client_change_id: string
  base_revision: number
  /**
   * The canonical FULL-DOCUMENT string (serializeFileMap output), exactly the
   * bytes the server stores and re-hashes; never a byte count.
   */
  change_bytes: string
  /** SHA-256 hex over exactly the change_bytes bytes. */
  change_hash: string
  files: FileMap
  /** Larger than the 32 KiB normal admission; must use the recovery window. */
  recovery: boolean
}

export interface ChangeReceipt {
  client_change_id: string
  workspace_id: string
  revision: number
  change_hash: string
  committed_at: string
}

export interface ServerDocument {
  workspace_id: string
  revision: number
  state_hash: string
  files: FileMap
}

export type SendOutcome =
  | { ok: true; receipt: ChangeReceipt }
  | {
      ok: false
      kind: 'network' | 'conflict' | 'idempotency' | 'quota' | 'rejected'
      /** Server error envelope code when the failure came from an HTTP response. */
      code?: string
      /** Server full document, required by the protocol on REVISION_CONFLICT. */
      serverDocument?: ServerDocument
      /** Retry-After backpressure hint in ms when the server provides one. */
      retryAfterMs?: number
      message?: string
    }

export type SyncPhase =
  | 'idle'
  | 'debouncing'
  | 'sending'
  | 'saved'
  | 'local-only'
  | 'conflict'
  | 'error'
  | 'frozen'

export interface AutosaveSnapshot {
  phase: SyncPhase
  /** Durable revision the client currently builds on. */
  baseRevision: number
  lastReceipt: ChangeReceipt | null
  /** Number of changes queued but not yet durably acknowledged. */
  unsentCount: number
  attemptInFlight: ChangeAttempt | null
  conflict: ConflictInfo | null
  online: boolean
  lastError: string | null
  /**
   * True when the queue head was stably rejected (lease expired / forbidden)
   * and saving waits for lease re-authorization instead of hot-retrying.
   */
  parkedReauth: boolean
}

export interface ConflictInfo {
  serverDocument: ServerDocument
  /** Local files that lost against the server copy (kept in local history). */
  localFiles: FileMap
  /** The change id whose attempt hit the conflict. */
  failedChangeId: string
}

export const IDLE_DEBOUNCE_MS = 1500
export const MAX_INTERVAL_MS = 5000
/** 6.6: a single client change up to 32 KiB rides the normal autosave path. */
export const NORMAL_CHANGE_ADMISSION_BYTES = 32 * 1024

/* ---------- network retry policy (MAJOR 2) ---------- */

export const NETWORK_RETRY_BASE_MS = 1500
export const NETWORK_RETRY_FACTOR = 2
export const NETWORK_RETRY_CAP_MS = 30000
/** Up to 40 percent additive jitter, mirroring the WSS backoff envelope. */
export const NETWORK_RETRY_JITTER_FACTOR = 0.4
/** Consecutive network failures allowed before the engine stops and errors. */
export const MAX_NETWORK_RETRY_ATTEMPTS = 5

/**
 * Exponential backoff for a lost response: attempt n waits base * 2^(n-1),
 * multiplied by (1 + rand * jitter), then capped. `rand` is injected so tests
 * are deterministic (Math.random in production).
 */
export function nextNetworkRetryMs(attempt: number, rand: number): number {
  const safeAttempt = Math.max(1, Math.floor(attempt))
  const clampedRand = Math.min(1, Math.max(0, rand))
  const exponential = NETWORK_RETRY_BASE_MS * Math.pow(NETWORK_RETRY_FACTOR, safeAttempt - 1)
  const jittered = exponential * (1 + clampedRand * NETWORK_RETRY_JITTER_FACTOR)
  return Math.round(Math.min(NETWORK_RETRY_CAP_MS, jittered))
}

/* ---------- full-document serialization ---------- */

/** Code-point key order: mirrors Python's sort_keys (not UTF-16 order). */
function codePointKeyOrder(a: string, b: string): number {
  const ca = Array.from(a)
  const cb = Array.from(b)
  for (let i = 0; i < Math.min(ca.length, cb.length); i++) {
    const d = (ca[i].codePointAt(0) ?? 0) - (cb[i].codePointAt(0) ?? 0)
    if (d !== 0) return d
  }
  return ca.length - cb.length
}

/**
 * Canonical full-document serialization: byte-for-byte the backend's
 * workspace.encode_document: json.dumps({"files": files}, sort_keys=True,
 * separators=(",", ":"), ensure_ascii=False) with entries {content, mode}.
 * The server rejects anything not canonically encoded, so the client MUST
 * produce exactly these bytes; change_hash is SHA-256 over this string.
 */
export function serializeFileMap(files: FileMap): string {
  const entries: Record<string, { content: string; mode: string }> = {}
  for (const path of Object.keys(files).sort(codePointKeyOrder)) {
    entries[path] = { content: files[path], mode: '100644' }
  }
  return JSON.stringify({ files: entries })
}

/** UTF-8 byte length of the serialized full document. */
export function utf8ByteLength(text: string): number {
  if (typeof TextEncoder !== 'undefined') return new TextEncoder().encode(text).length
  // ASCII fallback for environments without TextEncoder (keeps SSR safe).
  let bytes = 0
  for (let i = 0; i < text.length; i++) {
    const code = text.charCodeAt(i)
    if (code < 0x80) bytes += 1
    else if (code < 0x800) bytes += 2
    else if (code >= 0xd800 && code <= 0xdbff) bytes += 4
    else bytes += 3
  }
  return bytes
}

export function fileMapBytes(files: FileMap): number {
  let total = 0
  for (const content of Object.values(files)) total += utf8ByteLength(content)
  return total
}

/** True when the full document fits the normal autosave admission. */
export function isNormalAdmission(files: FileMap): boolean {
  return fileMapBytes(files) <= NORMAL_CHANGE_ADMISSION_BYTES
}

/* ---------- timers ---------- */

export interface AutosaveTimers {
  setTimeout(fn: () => void, ms: number): unknown
  clearTimeout(handle: unknown): void
}

function defaultTimers(): AutosaveTimers {
  if (typeof window !== 'undefined' && typeof window.setTimeout === 'function') {
    return {
      setTimeout: (fn, ms) => window.setTimeout(fn, ms),
      clearTimeout: (h) => window.clearTimeout(h as number),
    }
  }
  return {
    setTimeout: (fn, ms) => setTimeout(fn, ms),
    clearTimeout: (h) => clearTimeout(h as ReturnType<typeof setTimeout>),
  }
}

export interface AutosaveEngineConfig {
  now?: () => number
  timers?: AutosaveTimers
  uuid?: () => string
  /** SHA-256 (hex) over the canonical serialized full document; injectable for tests. */
  hashFiles?: (canonical: string) => Promise<string>
  /** Persist sink (IndexedDB wiring); invoked on every durable-side change. */
  onPersist?: (persist: AutosavePersist) => void
  /** Adopt server content into the editor after "take server". */
  onAdoptServerFiles?: (files: FileMap, revision: number) => void
  /** Losing document archived (never silently deleted). */
  onArchiveLoser?: (entry: { kind: 'conflict-loser' | 'pre-freeze'; files: FileMap; atMs: number }) => void
  idleMs?: number
  maxIntervalMs?: number
  workspaceId: string
  initialRevision: number
}

export interface AutosavePersist {
  /**
   * The ENTIRE durable queue after the mutation, oldest first (MINOR 7): the
   * head rides inside the array and is never written separately. null or an
   * empty array clears the stored record; the same persist that carries a
   * receipt also drops that change's entry.
   */
  pending?: Array<{ client_change_id: string; files: FileMap; queued_at_ms: number }> | null
  receipt?: ChangeReceipt
  acked?: { revision: number; state_hash: string | null; files: FileMap; saved_at_ms: number }
}

interface QueuedChange {
  client_change_id: string
  files: FileMap
  queuedAtMs: number
  lastEditAtMs: number
}

/** The autosave state machine. See module header for the invariants. */
export class AutosaveEngine {
  private cfg: AutosaveEngineConfig
  private now: () => number
  private timers: AutosaveTimers
  private uuid: () => string
  private hashFiles: (canonical: string) => Promise<string>

  private timer: unknown = null
  private queue: QueuedChange[] = []
  private inFlight: ChangeAttempt | null = null
  /** The in-flight attempt's original enqueue time (durable ordering). */
  private inFlightQueuedAtMs = 0
  /** Set when the in-flight attempt's outcome must be dropped (freeze). */
  private discardInFlightId: string | null = null
  /**
   * Change ids whose bytes are SEALED: parked after a lost response, replayed
   * from the durable store, or otherwise already sent under that id. docChanged
   * must never mutate a sealed queue entry (same id + different bytes is the
   * exact recipe for a guaranteed IDEMPOTENCY_CONFLICT); it mints a new change.
   */
  private sealedIds = new Set<string>()

  private baseRevision: number
  private lastReceipt: ChangeReceipt | null = null
  private conflict: ConflictInfo | null = null
  private online = true
  private frozen = false
  private lastError: string | null = null
  /** Consecutive network failures on the current head (drives the backoff). */
  private networkRetries = 0
  /** Consecutive quota/backpressure failures (same bounded retry discipline). */
  private quotaRetries = 0
  /** True when saving stopped: retry budget exhausted or a stable rejection. */
  private errored = false
  /** True when the parked head waits for lease re-authorization, not editing. */
  private parkedReauth = false
  private listeners = new Set<(snapshot: AutosaveSnapshot) => void>()

  constructor(cfg: AutosaveEngineConfig) {
    this.cfg = cfg
    this.now = cfg.now ?? (() => Date.now())
    this.timers = cfg.timers ?? defaultTimers()
    this.uuid = cfg.uuid ?? (() => crypto.randomUUID())
    this.hashFiles =
      cfg.hashFiles ??
      (async (canonical: string) => {
        const data = new TextEncoder().encode(canonical)
        const digest = await crypto.subtle.digest('SHA-256', data)
        return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, '0')).join('')
      })
    this.baseRevision = cfg.initialRevision
  }

  get workspaceId(): string {
    return this.cfg.workspaceId
  }

  subscribe(listener: (snapshot: AutosaveSnapshot) => void): () => void {
    this.listeners.add(listener)
    listener(this.snapshot())
    return () => {
      this.listeners.delete(listener)
    }
  }

  snapshot(): AutosaveSnapshot {
    return {
      phase: this.phase(),
      baseRevision: this.baseRevision,
      lastReceipt: this.lastReceipt,
      unsentCount: this.queue.length,
      attemptInFlight: this.inFlight,
      conflict: this.conflict,
      online: this.online,
      lastError: this.lastError,
      parkedReauth: this.parkedReauth,
    }
  }

  private phase(): SyncPhase {
    if (this.frozen) return 'frozen'
    if (this.conflict) return 'conflict'
    if (this.errored) return 'error'
    if (!this.online) return 'local-only'
    if (this.inFlight) return 'sending'
    if (this.queue.length > 0) return 'debouncing'
    return this.lastReceipt ? 'saved' : 'idle'
  }

  private emit(): void {
    const snapshot = this.snapshot()
    for (const listener of this.listeners) {
      try {
        listener(snapshot)
      } catch {
        // A broken UI listener must never break the durable path.
      }
    }
  }

  private armTimer(): void {
    if (this.timer !== null || this.frozen || this.conflict) return
    if (!this.online) return
    if (this.inFlight) return
    // Parked states wait for re-authorization or an explicit user action; a
    // debounce tick must never turn them into a hot retry loop.
    if (this.errored) return
    if (this.queue.length === 0) return
    const nowMs = this.now()
    const head = this.queue[0]
    const idleDeadline = head.lastEditAtMs + (this.cfg.idleMs ?? IDLE_DEBOUNCE_MS)
    const maxDeadline = head.queuedAtMs + (this.cfg.maxIntervalMs ?? MAX_INTERVAL_MS)
    const delay = Math.max(0, Math.min(idleDeadline, maxDeadline) - nowMs)
    this.timer = this.timers.setTimeout(() => {
      this.timer = null
      void this.flushQueue()
    }, delay)
  }

  private clearTimer(): void {
    if (this.timer !== null) {
      this.timers.clearTimeout(this.timer)
      this.timer = null
    }
  }

  /* ---------- durable queue mirror (MINOR 7) ---------- */

  /**
   * Whole-queue durable snapshot: the in-flight attempt rides at the head
   * (it was shifted out of the queue but is not acked yet; a crash must not
   * lose it, and its idempotency key makes the reload replay exactly-once),
   * followed by every queued change, oldest first.
   */
  private queuePersistSnapshot(): Array<{ client_change_id: string; files: FileMap; queued_at_ms: number }> {
    const inFlightEntry = this.inFlight
      ? [{ client_change_id: this.inFlight.client_change_id, files: this.inFlight.files, queued_at_ms: this.inFlightQueuedAtMs }]
      : []
    return [
      ...inFlightEntry,
      ...this.queue.map((entry) => ({
        client_change_id: entry.client_change_id,
        files: entry.files,
        queued_at_ms: entry.queuedAtMs,
      })),
    ]
  }

  /** Persist the whole queue; an empty queue clears the durable record. */
  private persistQueue(): void {
    this.cfg.onPersist?.({ pending: this.queuePersistSnapshot() })
  }

  /** Participant (or CodeMirror) edited the document; files is the full map. */
  docChanged(files: FileMap): void {
    if (this.frozen || this.conflict) return
    const nowMs = this.now()
    const existing = this.queue[this.queue.length - 1]
    if (existing && !this.sealedIds.has(existing.client_change_id)) {
      existing.files = files
      existing.lastEditAtMs = nowMs
      // Same change continues: the queued id was never sent, so it stays.
    } else {
      // No open tail change, or the tail is SEALED (parked after a lost
      // response, or replayed from the durable store): mint a NEW queued
      // change. Reusing the sealed id with new bytes would guarantee an
      // IDEMPOTENCY_CONFLICT on the next send and wedge the queue.
      this.queue.push({
        client_change_id: this.uuid(),
        files,
        queuedAtMs: nowMs,
        lastEditAtMs: nowMs,
      })
    }
    // Durable pending mirrors the WHOLE queue (MINOR 7): the head id and head
    // bytes travel together with every change queued behind them, on screen
    // and in IndexedDB, in a single write.
    this.persistQueue()
    this.clearTimer()
    this.armTimer()
    this.emit()
  }

  /** Explicit save (Ctrl+S, hide, submit): bypass the idle wait. */
  flushNow(): void {
    this.clearTimer()
    // A deliberate save is a user action: the retry budget restarts so a
    // parked error state gets one clean attempt instead of staying wedged.
    this.networkRetries = 0
    this.quotaRetries = 0
    this.errored = false
    void this.flushQueue()
  }

  setOnline(online: boolean): void {
    this.online = online
    if (online) {
      this.clearTimer()
      this.armTimer()
    } else {
      this.clearTimer()
    }
    this.emit()
  }

  /**
   * Reconnect replay (6.4): pending changes are pushed back with their
   * ORIGINAL client_change_id values and replayed immediately; the send loop
   * advances the revision after each receipt. The client does not assume its
   * local state is current: each replay rides the refreshed base_revision.
   * Entries MAY carry base_revision (the planReplay output): the first entry's
   * server revision becomes the replay base so the stored bytes apply on top
   * of the server's current state instead of the stale pre-outage revision.
   * Replayed entries are SEALED: their ids keep their original bytes and
   * concurrent edits mint fresh change ids behind them.
   */
  enqueueReplay(entries: Array<{ client_change_id: string; files: FileMap; queued_at_ms: number; base_revision?: number }>): void {
    if (this.frozen) return
    const nowMs = this.now()
    for (const entry of entries) {
      if (typeof entry.base_revision === 'number' && entry.base_revision > this.baseRevision) {
        this.baseRevision = entry.base_revision
      }
      this.sealedIds.add(entry.client_change_id)
      this.queue.push({
        client_change_id: entry.client_change_id,
        files: entry.files,
        queuedAtMs: nowMs,
        lastEditAtMs: nowMs,
      })
    }
    if (entries.length > 0) {
      // Replayed entries are durable too: a crash mid-replay must not lose
      // them (the ids stay exactly-once via the sealed original bytes).
      this.persistQueue()
      this.clearTimer()
      void this.flushQueue()
    }
    this.emit()
  }

  /** Current durable base revision (advanced by every accepted receipt). */
  currentBaseRevision(): number {
    return this.baseRevision
  }

  adoptServerDocument(doc: ServerDocument): void {
    this.baseRevision = doc.revision
    this.emit()
  }

  /**
   * Lease re-authorization happened (the workspace lease was re-issued or
   * renewed): a parked attempt waiting for re-authorization is flushed again
   * with the SAME id and its ORIGINAL sealed bytes. Other parked states stay
   * parked until the user acts.
   */
  resumeParked(): void {
    if (this.frozen || this.conflict) return
    if (!this.parkedReauth) return
    this.parkedReauth = false
    this.errored = false
    this.networkRetries = 0
    this.quotaRetries = 0
    this.clearTimer()
    void this.flushQueue()
  }

  /**
   * Level 4 freeze: discard the pre-freeze pending queue. Unacknowledged
   * pre-freeze edits cannot ride into Level 4 (6.4); the losing content is
   * archived locally, never silently deleted.
   */
  discardPendingQueue(): void {
    this.clearTimer()
    const nowMs = this.now()
    for (const entry of this.queue) {
      this.cfg.onArchiveLoser?.({ kind: 'pre-freeze', files: entry.files, atMs: nowMs })
    }
    this.queue = []
    // The durable mirror drops entirely - in-flight attempt included (MINOR
    // 7): a reload after the freeze must never replay archived pre-freeze
    // edits, and the frozen engine drops the in-flight outcome anyway.
    this.cfg.onPersist?.({ pending: null })
    if (this.inFlight) this.discardInFlightId = this.inFlight.client_change_id
    this.frozen = true
    this.emit()
  }

  /* ---------- conflict resolution (6.3 step 11) ---------- */

  /**
   * Choice 1: "take server": discard the local draft and adopt the server
   * revision. The losing local document is archived, not deleted.
   */
  takeServer(): void {
    if (!this.conflict) return
    const { serverDocument, localFiles } = this.conflict
    this.cfg.onArchiveLoser?.({ kind: 'conflict-loser', files: localFiles, atMs: this.now() })
    this.cfg.onAdoptServerFiles?.(serverDocument.files, serverDocument.revision)
    this.baseRevision = serverDocument.revision
    this.queue = []
    this.clearTimer()
    this.conflict = null
    this.errored = false
    this.parkedReauth = false
    this.networkRetries = 0
    this.quotaRetries = 0
    this.cfg.onPersist?.({ pending: null })
    this.emit()
  }

  /**
   * Choice 2: "overwrite with mine": submit the local full document as a NEW
   * revision against the server's CURRENT base_revision. A fresh
   * client_change_id marks it as a deliberate new submission (the losing
   * server-side attempt id stays in history via the conflict record).
   */
  overwriteWithMine(): void {
    if (!this.conflict) return
    const { serverDocument, localFiles } = this.conflict
    this.baseRevision = serverDocument.revision
    this.conflict = null
    this.queue.push({
      client_change_id: this.uuid(),
      files: localFiles,
      queuedAtMs: this.now(),
      lastEditAtMs: this.now(),
    })
    this.persistQueue()
    this.clearTimer()
    void this.flushQueue()
    this.emit()
  }

  /* ---------- send loop ---------- */

  private async flushQueue(): Promise<void> {
    if (this.frozen || this.conflict) return
    if (!this.online) {
      this.emit()
      return
    }
    if (this.inFlight) return
    const head = this.queue.shift()
    if (!head) {
      this.emit()
      return
    }
    const files = head.files
    // Canonical full-document string: change_bytes IS these bytes and
    // change_hash is SHA-256 over exactly them (the server re-computes both
    // and additionally rejects non-canonically encoded documents).
    const canonical = serializeFileMap(files)
    const attempt: ChangeAttempt = {
      client_change_id: head.client_change_id,
      base_revision: this.baseRevision,
      change_bytes: canonical,
      change_hash: '',
      files,
      recovery: utf8ByteLength(canonical) > NORMAL_CHANGE_ADMISSION_BYTES,
    }
    // F18: set inFlight BEFORE the first await: a concurrent flushNow or
    // enqueueReplay during hash computation must never double-send.
    this.inFlight = attempt
    this.inFlightQueuedAtMs = head.queuedAtMs
    this.lastError = null
    this.emit()
    attempt.change_hash = await this.hashFiles(canonical)
    let outcome: SendOutcome
    try {
      outcome = await this.send(attempt)
    } catch (err) {
      outcome = { ok: false, kind: 'network', message: err instanceof Error ? err.message : 'send failed' }
    }
    this.settle(attempt, outcome)
  }

  private async send(attempt: ChangeAttempt): Promise<SendOutcome> {
    // Overridden wholesale in tests through the sender hook; production uses
    // sendWorkspaceChanges from ./workspace-api via setSender.
    if (!this.sender) {
      return { ok: false, kind: 'network', message: 'no sender configured' }
    }
    return this.sender(attempt)
  }

  private sender: ((attempt: ChangeAttempt) => Promise<SendOutcome>) | null = null

  setSender(sender: (attempt: ChangeAttempt) => Promise<SendOutcome>): void {
    this.sender = sender
  }

  private settle(attempt: ChangeAttempt, outcome: SendOutcome): void {
    // A frozen client drops the outcome of an attempt that was in flight at
    // the freeze boundary; the queue is already discarded.
    if (this.discardInFlightId === attempt.client_change_id) {
      this.discardInFlightId = null
      this.inFlight = null
      this.inFlightQueuedAtMs = 0
      return
    }
    if (this.inFlight?.client_change_id === attempt.client_change_id) {
      this.inFlight = null
      this.inFlightQueuedAtMs = 0
    }

    if (outcome.ok) {
      const receipt = outcome.receipt
      // A durable acknowledgment ends every stall: unseal the change and
      // clear the parked flags.
      this.sealedIds.delete(attempt.client_change_id)
      this.networkRetries = 0
      this.quotaRetries = 0
      this.errored = false
      this.parkedReauth = false
      // Receipts only count when they match the attempt (unique key returns
      // the ORIGINAL receipt on replay, which still matches by id).
      if (receipt.client_change_id !== attempt.client_change_id) {
        this.lastError = 'receipt for a different change id'
        this.lastReceipt = receipt
        this.baseRevision = Math.max(this.baseRevision, receipt.revision)
      } else {
        this.lastReceipt = receipt
        // MAJOR B: a replayed original receipt (same id, server dedupe) can
        // carry a LOWER revision than the mounted base when a teammate or a
        // second tab advanced the workspace meanwhile. The base revision is
        // a floor: it advances on receipts and never regresses.
        this.baseRevision = Math.max(this.baseRevision, receipt.revision)
        this.cfg.onPersist?.({
          receipt,
          acked: {
            revision: receipt.revision,
            state_hash: null,
            files: attempt.files,
            saved_at_ms: this.now(),
          },
          // The receipt clears the change from the durable queue (MAJOR B):
          // the remaining entries stay behind it; an empty queue deletes the
          // record so a reload never replays an already-acked change.
          pending: this.queuePersistSnapshot(),
        })
      }
    } else if (outcome.kind === 'conflict') {
      // Halt: exactly two explicit choices, no automatic merge.
      this.conflict = {
        serverDocument: outcome.serverDocument ?? {
          workspace_id: this.workspaceId,
          revision: this.baseRevision,
          state_hash: '',
          files: {},
        },
        localFiles: attempt.files,
        failedChangeId: attempt.client_change_id,
      }
      this.clearTimer()
      this.emit()
      return
    } else if (outcome.kind === 'network') {
      // Lost response: the attempt parks at the head with its id SEALED so
      // the retry (or the reconnect replay) reuses the SAME id with the
      // ORIGINAL bytes; concurrent edits mint new ids behind it.
      this.lastError = outcome.message ?? 'lost response'
      this.sealedIds.add(attempt.client_change_id)
      this.queue.unshift({
        client_change_id: attempt.client_change_id,
        files: attempt.files,
        queuedAtMs: this.now(),
        lastEditAtMs: this.now(),
      })
      // The parked head stays durable with everything queued behind it.
      this.persistQueue()
      if (!this.online) {
        // Offline park: setOnline(true) on reconnect re-arms the send loop.
        this.emit()
        return
      }
      this.networkRetries += 1
      if (this.networkRetries >= MAX_NETWORK_RETRY_ATTEMPTS) {
        // Retry budget exhausted: stop, park, and surface the error phase
        // with the last failure. flushNow() (Save now) restarts the budget.
        this.errored = true
        this.clearTimer()
        this.emit()
        return
      }
      const delay = nextNetworkRetryMs(this.networkRetries, Math.random())
      this.timer = this.timers.setTimeout(() => {
        this.timer = null
        void this.flushQueue()
      }, delay)
      this.emit()
      return
    } else if (outcome.kind === 'quota') {
      // Server-driven backpressure: the server asked to retry, so keep the
      // change queued and ride the provided hint (6.6 durable retention).
      // The retry rides the SAME bounded discipline as a lost response:
      // jittered exponential backoff with the Retry-After hint as a floor,
      // a capped consecutive budget, and the error phase once the budget is
      // spent (an explicit save restarts it). The id stays SEALED so the
      // retry keeps the ORIGINAL bytes under the SAME idempotency key.
      this.lastError = `quota${outcome.code ? ` (${outcome.code})` : ''}${outcome.message ? `: ${outcome.message}` : ''}`
      this.sealedIds.add(attempt.client_change_id)
      this.queue.unshift({
        client_change_id: attempt.client_change_id,
        files: attempt.files,
        queuedAtMs: this.now(),
        lastEditAtMs: this.now(),
      })
      this.persistQueue()
      this.quotaRetries += 1
      if (this.quotaRetries >= MAX_NETWORK_RETRY_ATTEMPTS) {
        // Backpressure budget exhausted: stop, park, and surface the error
        // phase instead of hammering the server forever.
        this.errored = true
        this.clearTimer()
        this.emit()
        return
      }
      const delay = Math.max(nextNetworkRetryMs(this.quotaRetries, Math.random()), outcome.retryAfterMs ?? 0)
      this.timer = this.timers.setTimeout(() => {
        this.timer = null
        void this.flushQueue()
      }, delay)
      this.emit()
      return
    } else {
      // idempotency / rejected: STABLE rejections. Sending the identical
      // attempt again cannot succeed (expired lease, closed level, replay-dead
      // idempotency pair), so park at the head with NO timer instead of hot-
      // retrying every 1.5 s, and surface the explicit waiting state. Lease
      // re-authorization (resumeParked) or an explicit save restarts it.
      this.lastError = `${outcome.kind}${outcome.code ? ` (${outcome.code})` : ''}${outcome.message ? `: ${outcome.message}` : ''}`
      this.sealedIds.add(attempt.client_change_id)
      this.queue.unshift({
        client_change_id: attempt.client_change_id,
        files: attempt.files,
        queuedAtMs: this.now(),
        lastEditAtMs: this.now(),
      })
      // The parked head stays durable with everything queued behind it.
      this.persistQueue()
      this.errored = true
      this.parkedReauth = outcome.code === 'WORKSPACE_LEASE_EXPIRED' || outcome.code === 'AUTH_FORBIDDEN'
      this.clearTimer()
      this.emit()
      return
    }

    this.emit()
    // One in flight: the next queued change goes out immediately after a
    // settlement (revision advanced by the receipt above).
    if (this.queue.length > 0 && this.online && !this.frozen && !this.conflict) {
      void this.flushQueue()
    } else {
      this.armTimer()
    }
  }

  destroy(): void {
    this.clearTimer()
    this.listeners.clear()
  }
}

/** UI-facing sync state label; one honest word per protocol situation. */
export function describeSyncPhase(snapshot: AutosaveSnapshot): {
  label: string
  tone: 'muted' | 'info' | 'ok' | 'warn' | 'signal' | 'danger'
  serverSaved: boolean
} {
  if (snapshot.phase === 'frozen') return { label: 'Level frozen', tone: 'info', serverSaved: false }
  if (snapshot.phase === 'conflict') return { label: 'Conflict: choose a version', tone: 'danger', serverSaved: false }
  if (snapshot.phase === 'error') {
    if (snapshot.parkedReauth) return { label: 'Reauthorization required', tone: 'warn', serverSaved: false }
    return { label: 'Save failed', tone: 'danger', serverSaved: false }
  }
  if (!snapshot.online || snapshot.phase === 'local-only') {
    return { label: 'local only, not server-saved', tone: 'warn', serverSaved: false }
  }
  if (snapshot.phase === 'sending') return { label: 'Saving to server…', tone: 'info', serverSaved: false }
  if (snapshot.phase === 'debouncing') return { label: 'Changes queued', tone: 'info', serverSaved: false }
  if (snapshot.phase === 'saved') return { label: 'Server-saved', tone: 'ok', serverSaved: true }
  return { label: 'In sync', tone: 'muted', serverSaved: false }
}
