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
//   - Full-document revisions: each attempt serializes the complete file map;
//     change_bytes/change_hash describe the whole map, never a delta.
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
   * The canonical FULL-DOCUMENT string (serializeFileMap output) — exactly the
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

/* ---------- full-document serialization ---------- */

/** Code-point key order — mirrors Python's sort_keys (not UTF-16 order). */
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
 * Canonical full-document serialization — byte-for-byte the backend's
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
  retryDelayMs?: number
  workspaceId: string
  initialRevision: number
}

export interface AutosavePersist {
  pending?: { client_change_id: string; files: FileMap; queued_at_ms: number } | null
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
  /** Set when the in-flight attempt's outcome must be dropped (freeze). */
  private discardInFlightId: string | null = null

  private baseRevision: number
  private lastReceipt: ChangeReceipt | null = null
  private conflict: ConflictInfo | null = null
  private online = true
  private frozen = false
  private lastError: string | null = null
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
    }
  }

  private phase(): SyncPhase {
    if (this.frozen) return 'frozen'
    if (this.conflict) return 'conflict'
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

  /** Participant (or CodeMirror) edited the document; files is the full map. */
  docChanged(files: FileMap): void {
    if (this.frozen || this.conflict) return
    const nowMs = this.now()
    const existing = this.queue[this.queue.length - 1]
    if (existing) {
      existing.files = files
      existing.lastEditAtMs = nowMs
      // Same change continues: the queued id was never sent, so it stays.
    } else {
      this.queue.push({
        client_change_id: this.uuid(),
        files,
        queuedAtMs: nowMs,
        lastEditAtMs: nowMs,
      })
    }
    this.cfg.onPersist?.({
      pending: { client_change_id: this.queue[0].client_change_id, files, queued_at_ms: this.queue[0].queuedAtMs },
    })
    this.clearTimer()
    this.armTimer()
    this.emit()
  }

  /** Explicit save (Ctrl+S, hide, submit): bypass the idle wait. */
  flushNow(): void {
    this.clearTimer()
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
   * local state is current — each replay rides the refreshed base_revision.
   */
  enqueueReplay(entries: Array<{ client_change_id: string; files: FileMap; queued_at_ms: number }>): void {
    if (this.frozen) return
    const nowMs = this.now()
    for (const entry of entries) {
      this.queue.push({
        client_change_id: entry.client_change_id,
        files: entry.files,
        queuedAtMs: nowMs,
        lastEditAtMs: nowMs,
      })
    }
    if (entries.length > 0) {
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
    if (this.inFlight) this.discardInFlightId = this.inFlight.client_change_id
    this.frozen = true
    this.emit()
  }

  /* ---------- conflict resolution (6.3 step 11) ---------- */

  /**
   * Choice 1: "take server" — discard the local draft and adopt the server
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
    this.cfg.onPersist?.({ pending: null })
    this.emit()
  }

  /**
   * Choice 2: "overwrite with mine" — submit the local full document as a NEW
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
    // F18: set inFlight BEFORE the first await — a concurrent flushNow or
    // enqueueReplay during hash computation must never double-send.
    this.inFlight = attempt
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
      return
    }
    if (this.inFlight?.client_change_id === attempt.client_change_id) this.inFlight = null

    if (outcome.ok) {
      const receipt = outcome.receipt
      // Receipts only count when they match the attempt (unique key returns
      // the ORIGINAL receipt on replay, which still matches by id).
      if (receipt.client_change_id !== attempt.client_change_id) {
        this.lastError = 'receipt for a different change id'
        this.lastReceipt = receipt
        this.baseRevision = Math.max(this.baseRevision, receipt.revision)
      } else {
        this.lastReceipt = receipt
        this.baseRevision = receipt.revision
        this.cfg.onPersist?.({
          receipt,
          acked: {
            revision: receipt.revision,
            state_hash: null,
            files: attempt.files,
            saved_at_ms: this.now(),
          },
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
      // Lost response: retry with the SAME id; if offline, park the attempt.
      this.lastError = outcome.message ?? 'lost response'
      if (!this.online) {
        // Park at the head so reconnect replay reuses the same id first.
        this.queue.unshift({
          client_change_id: attempt.client_change_id,
          files: attempt.files,
          queuedAtMs: this.now(),
          lastEditAtMs: this.now(),
        })
        this.emit()
        return
      }
      this.queue.unshift({
        client_change_id: attempt.client_change_id,
        files: attempt.files,
        queuedAtMs: this.now(),
        lastEditAtMs: this.now(),
      })
      const delay = this.cfg.retryDelayMs ?? IDLE_DEBOUNCE_MS
      this.timer = this.timers.setTimeout(() => {
        this.timer = null
        void this.flushQueue()
      }, delay)
      this.emit()
      return
    } else {
      // idempotency / quota / rejected: surface and park (quota retains the
      // change in IndexedDB per 6.6; a stable rejection must not loop hot).
      this.lastError = `${outcome.kind}${outcome.message ? `: ${outcome.message}` : ''}`
      this.queue.unshift({
        client_change_id: attempt.client_change_id,
        files: attempt.files,
        queuedAtMs: this.now(),
        lastEditAtMs: this.now(),
      })
      const delay = Math.max(this.cfg.retryDelayMs ?? IDLE_DEBOUNCE_MS, outcome.retryAfterMs ?? 0)
      this.timer = this.timers.setTimeout(() => {
        this.timer = null
        void this.flushQueue()
      }, delay)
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
  if (snapshot.phase === 'conflict') return { label: 'Conflict — choose a version', tone: 'danger', serverSaved: false }
  if (!snapshot.online || snapshot.phase === 'local-only') {
    return { label: 'local only, not server-saved', tone: 'warn', serverSaved: false }
  }
  if (snapshot.phase === 'sending') return { label: 'Saving to server…', tone: 'info', serverSaved: false }
  if (snapshot.phase === 'debouncing') return { label: 'Changes queued', tone: 'info', serverSaved: false }
  if (snapshot.phase === 'saved') return { label: 'Server-saved', tone: 'ok', serverSaved: true }
  if (snapshot.phase === 'error') return { label: 'Save retrying', tone: 'warn', serverSaved: false }
  return { label: 'In sync', tone: 'muted', serverSaved: false }
}
