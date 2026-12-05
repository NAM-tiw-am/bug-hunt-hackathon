// Four-level participant workspace (/level/:n/run).
//
// Levels 1-2: read-only repository viewer + structured flag panel.
// Levels 3-4: editable editor, build panel (runner disabled by default),
// artifact upload and computed-diff submission.
//
// Persistence is two-layer: IndexedDB for instant restore, the versioned
// server draft for durability and server-owned auto-submit. Local data is
// cleared ONLY after the server acknowledges a submission with a 202 receipt;
// an ambiguous submit retries with the same idempotency key.
//
// v3.6 convergence decision (remaining-work register, sections 4/7): the
// server draft autosave (PUT /v1/levels/{n}/draft) is KEPT deliberately - it
// is server-owned durability, not a parallel truth. The backend deadline
// auto-submit builds its payload from app.level_drafts
// (backend/app/auto_submit.py `_auto_payload_for` for the L1/2 flags;
// backend/app/level_submission.py `_compute_diff_from_draft` for the L3/4
// computed diff), and Levels 1-2 are submitted ONLY through
// POST /v1/levels/{n}/submit (the workspace fence refuses level_no < 3,
// backend/app/workspace_submissions.py). What DID converge: the draft
// autosave now runs through one controller (lib/workspace-sync/legacy-draft)
// with a one-in-flight discipline and a LATCHING freeze - once the
// server-owned workspace status reports frozen, no draft write is attempted
// again and the status chip cannot contradict the freeze banner. The
// submission path is server-owned end to end: every graded submission is an
// explicit, user-confirmed POST /v1/levels/{n}/submit with an Idempotency-Key
// (the server locks the pointer + stage row, reads clock_timestamp() once and
// validates in order), and the offline outbox replays those SAME bytes under
// the SAME key so the server records each submission at most once (REM-030).
//
// Layout: the page keeps its own full-bleed chrome and now carries the
// purpose-built IDE composition recovered from the pre-101 workspace
// prototype (visual shape only, no demo data): title bar, activity rail,
// primary sidebar (repository explorer), editor group (file tabs,
// breadcrumb, editor surface), resizable right dock, collapsible bottom
// panel (build, artifacts, outbox) and a mono status bar. Every rendered
// value comes from the same server queries as before; only the arrangement
// changed.

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { Navigate, useNavigate, useParams } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  fetchWorkspace,
  fetchRepoFile,
  fetchLevelDraft,
  putLevelDraft,
  submitLevelWithKey,
  fetchProgress,
} from '../../lib/api-levels'
import type { ArtifactSummary, FlagDraft, LevelSubmitBody } from '../../lib/api-levels'
import { guardRedirect, nodePath } from '../../lib/guards'
import { useLevelsQuery, useProgressQuery, useServerNow } from '../../lib/event-session'
import { api, ApiRequestError, newIdempotencyKey } from '../../lib/api'
import { useAuth } from '../../lib/auth'
import {
  clearWorkspaceState,
  enqueueOutboxEntry,
  listOutboxEntries,
  loadWorkspaceState,
  reconcileWorkspace,
  removeOutboxEntry,
  saveWorkspaceState,
  serverDraftToWorkspace,
} from '../../lib/persistence'
import type { OutboxEntry, WorkspacePersistedState } from '../../lib/persistence'
import { submitFromOutbox } from '../../lib/api-levels'
import { buildMultiFileDiff } from '../../lib/diff'
import { fmtCountdown, fmtDateTime } from '../../lib/format'
import { EventProgressBar } from '../../components/event/ProgressBar'
import { EventWarnings } from '../../components/event/Warnings'
import { ConfirmModal } from '../../components/event/ConfirmModal'
import { FlagPanel } from '../../components/workspace/FlagPanel'
import type { FlagSelection } from '../../components/workspace/FlagPanel'
import { CodeViewer } from '../../components/workspace/CodeViewer'
import { WorkspaceEditor } from '../../components/workspace/editor/WorkspaceEditor'
import { resolveClipboardPolicy, restrictiveClipboardPolicy } from '../../lib/workspace-sync/clipboard-policy'
import type { LeaseSnapshot } from '../../lib/workspace-sync/clipboard-policy'
import { reportMalpractice } from '../../lib/malpractice-reporter'
import { useWorkspaceLease, workspaceFrozenFromView } from '../../lib/workspace-sync/useWorkspaceLease'
import {
  convergeDraftSaveStatus,
  createDraftAutosave,
} from '../../lib/workspace-sync/legacy-draft'
import type { DraftAutosaveStatus } from '../../lib/workspace-sync/legacy-draft'
import { BuildPanel } from '../../components/workspace/BuildPanel'
import { ArtifactsPanel } from '../../components/workspace/ArtifactsPanel'
import { UploadDialog } from '../../components/workspace/UploadDialog'
import type { StagedArtifact } from '../../components/workspace/UploadDialog'
import { Button, Chip, ErrorBanner, EmptyState, LoadingShell, StatusChip } from '../../ui/components'
import { FolderIcon, FlagIcon, ReceiptIcon, TerminalCaretIcon } from '../../ui/icons'
import {
  ActivityRail,
  BottomPanel,
  CodespaceStatusBar,
  EditorFileTabs,
  ExplorerSidebar,
  WorkspaceDock,
} from '../../components/workspace/codespace/Codespace'
import type { RailItem } from '../../components/workspace/codespace/Codespace'

/** Autosave statuses come from the draft controller; submission states from doSubmit. */
type SaveStatus = DraftAutosaveStatus | 'submit-queued' | 'queued-offline' | 'accepted'

type DockTabId = 'report' | 'submission' | 'details'
type BottomTabId = 'build' | 'artifacts' | 'outbox'

const SAVE_CHIP: Record<SaveStatus, { label: string; tone: 'muted' | 'info' | 'ok' | 'warn' | 'signal' | 'danger' }> = {
  idle: { label: 'Draft empty', tone: 'muted' },
  'saved-local': { label: 'Saved locally', tone: 'info' },
  'saving-server': { label: 'Saving to server', tone: 'info' },
  'saved-server': { label: 'Saved to server', tone: 'ok' },
  'submit-queued': { label: 'Submit queued', tone: 'warn' },
  'queued-offline': { label: 'Saved offline - will submit when connection returns', tone: 'warn' },
  accepted: { label: 'Submission accepted', tone: 'ok' },
  'save-failed': { label: 'Save failed - retry', tone: 'danger' },
  frozen: { label: 'Level frozen', tone: 'info' },
}

export default function LevelWorkspace() {
  const { levelNo } = useParams()
  const n = Number(levelNo)
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const { user } = useAuth()
  const nowMs = useServerNow()
  const levelsQ = useLevelsQuery()
  const progressQ = useProgressQuery()

  const editable = n >= 3

  const workspaceQ = useQuery({
    queryKey: ['level-workspace', n],
    queryFn: () => fetchWorkspace(n),
    enabled: Number.isInteger(n) && n >= 1 && n <= 4,
    retry: false,
    staleTime: 0,
    gcTime: 0,
  })

  const configQ = useQuery({
    queryKey: ['config'],
    queryFn: async () => {
      try {
        return await api<{ runner_enabled: boolean }>('/v1/config')
      } catch {
        return null
      }
    },
    staleTime: 60_000,
  })

  /* ---------- workspace state ---------- */
  const [flags, setFlags] = useState<FlagDraft[]>([])
  const [tabs, setTabs] = useState<string[]>([])
  const [activePath, setActivePath] = useState<string | null>(null)
  const [selection, setSelection] = useState<FlagSelection | null>(null)
  const [editedFiles, setEditedFiles] = useState<Record<string, string>>({})
  const [baseFiles, setBaseFiles] = useState<Record<string, string>>({})
  const [artifact, setArtifact] = useState<StagedArtifact | null>(null)
  const [artifactsTick, setArtifactsTick] = useState(0)
  const [uploadOpen, setUploadOpen] = useState(false)
  const [submitOpen, setSubmitOpen] = useState(false)
  const [submitConfirmEmpty, setSubmitConfirmEmpty] = useState(false)
  const [submitMode, setSubmitMode] = useState<'compute_diff' | 'artifact'>('compute_diff')
  const [submitting, setSubmitting] = useState(false)
  const [submitError, setSubmitError] = useState<ApiRequestError | null>(null)
  const [saveStatus, setSaveStatus] = useState<SaveStatus>('idle')
  const [restoreNotice, setRestoreNotice] = useState<string | null>(null)
  const [outbox, setOutbox] = useState<OutboxEntry[]>([])
  const [draining, setDraining] = useState(false)
  const [online, setOnline] = useState<boolean>(() => (typeof navigator === 'undefined' ? true : navigator.onLine))
  const [conflict, setConflict] = useState<{ local: WorkspacePersistedState; serverState: WorkspacePersistedState } | null>(null)
  /* Codespace chrome state: sidebar visibility, right dock and bottom panel. */
  const [sidebarOpen, setSidebarOpen] = useState(true)
  const [dockCollapsed, setDockCollapsed] = useState(false)
  const [dockTab, setDockTab] = useState<DockTabId>(editable ? 'submission' : 'report')
  const [dockWidth, setDockWidth] = useState(340)
  const [bottomOpen, setBottomOpen] = useState(false)
  const [bottomTab, setBottomTab] = useState<BottomTabId>('build')

  // The route reuses the component across /level/:n/run navigations, so the
  // dock follows the level kind whenever it changes.
  useEffect(() => {
    setDockTab(editable ? 'submission' : 'report')
  }, [editable])

  const draftVersionRef = useRef<number>(0)
  const restoredRef = useRef<number>(0)
  const idemKeyRef = useRef<string | null>(null)

  const ws = workspaceQ.data ?? null
  const pointer = progressQ.data?.pointer ?? null
  const redirect = useMemo(() => guardRedirect(pointer, n, 'run'), [pointer, n])

  const files = ws?.files ?? []
  const limits = ws
    ? { maxFlags: ws.limits.max_flags, maxSpan: ws.limits.max_span, maxLocations: ws.limits.max_locations }
    : { maxFlags: 12, maxSpan: 25, maxLocations: n === 2 ? 5 : 1 }

  /* ---------- draft serialization ---------- */

  const toPersisted = useCallback(
    (updatedAt?: number): WorkspacePersistedState => ({
      schemaVersion: 1,
      userId: user?.id ?? '',
      levelNo: n,
      tabs,
      activePath,
      scrollPositions: {},
      selection: selection ? { path: selection.path, start: selection.start, end: selection.end } : null,
      flags: editable ? null : flags,
      files: editable ? editedFiles : null,
      updatedAt: updatedAt ?? Date.now(),
    }),
    [user, n, tabs, activePath, selection, editable, flags, editedFiles],
  )

  const draftPayload = useCallback(
    (state: WorkspacePersistedState): Record<string, unknown> => {
      const payload: Record<string, unknown> = {
        __workspace: {
          tabs: state.tabs,
          activePath: state.activePath,
          scrollPositions: state.scrollPositions,
          selection: state.selection,
        },
      }
      if (state.flags !== null) payload.flags = state.flags
      if (state.files !== null) payload.files = state.files
      return payload
    },
    [],
  )

  /* ---------- legacy draft autosave (server-owned durability) ---------- */

  // The versioned server draft is what the backend auto-submit and the
  // server-computed diff read (see the header note), so it stays. The writes
  // run through one controller: one PUT in flight at a time and a LATCHING
  // freeze - once the server-owned workspace status reports frozen, no draft
  // write is attempted again and a PUT already on the wire cannot resurrect
  // the saved-server status. Latest-state refs keep the one-time controller
  // callbacks current without re-creating it.
  const latestRef = useRef({ ws, n, toPersisted, draftPayload })
  latestRef.current = { ws, n, toPersisted, draftPayload }
  const statusHandlerRef = useRef<(status: DraftAutosaveStatus) => void>(() => undefined)
  const frozenRef = useRef(false)

  const draftCtl = useMemo(
    () =>
      createDraftAutosave({
        frozen: () => frozenRef.current,
        empty: () => {
          const state = latestRef.current.toPersisted()
          return !((state.flags !== null && state.flags.length > 0) || (state.files !== null && Object.keys(state.files).length > 0))
        },
        saveLocal: () => saveWorkspaceState(latestRef.current.toPersisted()),
        // F-B-09/DRAFT_VERSION_CONFLICT: the server versions the draft; on a
        // stale version, re-read the server version once and retry the SAME
        // payload against it (never blind-overwrite server state).
        saveServer: async () => {
          const { ws: current, n: level, toPersisted: build, draftPayload: payload } = latestRef.current
          if (!current) return true
          try {
            const res = await putLevelDraft(level, { payload: payload(build()), version: draftVersionRef.current })
            draftVersionRef.current = res.version
            return true
          } catch (err) {
            if (!(err instanceof ApiRequestError) || err.code !== 'DRAFT_VERSION_CONFLICT') return false
            try {
              const latest = await fetchLevelDraft(level)
              draftVersionRef.current = latest.version
              const res = await putLevelDraft(level, { payload: payload(build()), version: latest.version })
              draftVersionRef.current = res.version
              return true
            } catch {
              return false
            }
          }
        },
        onStatus: (status) => statusHandlerRef.current(status),
      }),
    [],
  )

  useEffect(() => {
    statusHandlerRef.current = setSaveStatus
  }, [])

  const flushNow = useCallback(async (): Promise<boolean> => draftCtl.flushNow(), [draftCtl])

  // Debounced local save.
  useEffect(() => {
    draftCtl.scheduleLocal()
  }, [flags, editedFiles, tabs, activePath, selection, draftCtl])

  // Debounced server save.
  useEffect(() => {
    draftCtl.scheduleServer()
  }, [flags, editedFiles, tabs, activePath, selection, draftCtl])

  // Flush on hide.
  useEffect(() => {
    const onVis = () => {
      if (document.visibilityState === 'hidden') void flushNow()
    }
    document.addEventListener('visibilitychange', onVis)
    return () => document.removeEventListener('visibilitychange', onVis)
  }, [flushNow])

  /* ---------- restore on entry ---------- */

  useEffect(() => {
    if (!ws || restoredRef.current === n || !user) return
    restoredRef.current = n
    draftVersionRef.current = ws.draft.version
    void (async () => {
      const local = await loadWorkspaceState(user.id, n).catch(() => null)
      const outcome = reconcileWorkspace(local, ws.draft, nowMs ?? undefined)
      if (outcome.chosen === 'conflict' && outcome.state) {
        // F-F-07/F-G-02: the two actions must offer genuinely different states.
        const serverState = serverDraftToWorkspace(ws.draft, user.id, n)
        setConflict({ local: local ?? serverState, serverState })
      }
      const chosen =
        outcome.chosen === 'server'
          ? serverDraftToWorkspace(ws.draft, user.id, n)
          : outcome.chosen === 'local'
            ? outcome.state
            : outcome.state
      if (!chosen) return
      const hasData =
        (chosen.flags !== null && chosen.flags.length > 0) ||
        (chosen.files !== null && Object.keys(chosen.files).length > 0) ||
        chosen.tabs.length > 0
      if (hasData) setRestoreNotice('Restored your latest work.')
      if (chosen.flags) setFlags(chosen.flags)
      if (chosen.files) setEditedFiles(chosen.files)
      if (chosen.tabs.length > 0) setTabs(chosen.tabs)
      if (chosen.activePath) setActivePath(chosen.activePath)
      else if (files.length > 0) setActivePath(files[0].path)
      if (chosen.selection) setSelection(chosen.selection)
      if (outcome.chosen === 'server') setSaveStatus('saved-server')
    })()
  }, [ws, n, user, files, nowMs])

  /* ---------- offline outbox (REM-030) ---------- */

  const refreshOutbox = useCallback(async (): Promise<void> => {
    try {
      setOutbox(await listOutboxEntries())
    } catch {
      // IndexedDB may be unavailable; the badge simply shows no entries.
    }
  }, [])

  useEffect(() => {
    void refreshOutbox()
  }, [refreshOutbox])

  // Drain the outbox when the connection returns: submitFromOutbox replays
  // each entry with its stored idempotency key, then the badge list refreshes.
  useEffect(() => {
    const onOnline = () => {
      setOnline(true)
      void (async () => {
        setDraining(true)
        try {
          await submitFromOutbox()
        } finally {
          setDraining(false)
          await refreshOutbox()
          void queryClient.invalidateQueries({ queryKey: ['progress'] })
          void queryClient.invalidateQueries({ queryKey: ['team-points'] })
        }
      })()
    }
    const onOffline = () => setOnline(false)
    window.addEventListener('online', onOnline)
    window.addEventListener('offline', onOffline)
    return () => {
      window.removeEventListener('online', onOnline)
      window.removeEventListener('offline', onOffline)
    }
  }, [refreshOutbox, queryClient])

  async function removeQueued(entry: OutboxEntry) {
    try {
      await removeOutboxEntry(entry)
      await refreshOutbox()
    } catch {
      // Removing is best-effort; the badge re-renders from the next refresh.
    }
  }

  async function retryQueued() {
    setDraining(true)
    try {
      await submitFromOutbox()
    } finally {
      setDraining(false)
      await refreshOutbox()
    }
  }

  /* ---------- file content ---------- */

  const fileQ = useQuery({
    queryKey: ['repo-file', n, activePath],
    queryFn: () => fetchRepoFile(activePath as string, n),
    enabled: Boolean(activePath),
    staleTime: 5 * 60_000,
  })

  useEffect(() => {
    if (fileQ.data && activePath) {
      setBaseFiles((prev) => (prev[activePath] === fileQ.data.content ? prev : { ...prev, [activePath]: fileQ.data.content }))
    }
  }, [fileQ.data, activePath])

  const displayContent = useMemo(() => {
    if (!activePath) return ''
    if (editable && activePath in editedFiles) return editedFiles[activePath]
    if (fileQ.data) return fileQ.data.content
    return ''
  }, [activePath, editable, editedFiles, fileQ.data])

  // F-G-01: never accept keystrokes while the file body is still loading or
  // failed to load; editing an empty placeholder would silently drop work.
  const fileLoadBlocked = Boolean(activePath) && (fileQ.isLoading || fileQ.isError)

  function openFile(path: string) {
    setActivePath(path)
    setTabs((t) => (t.includes(path) ? t : [...t, path].slice(-8)))
    if (fileQ.data && selection && selection.path !== path) setSelection(null)
    void flushNow()
  }

  function closeTab(path: string) {
    setTabs((t) => t.filter((p) => p !== path))
    if (activePath === path) {
      const next = tabs.filter((p) => p !== path)[0] ?? files[0]?.path ?? null
      setActivePath(next)
    }
    void flushNow()
  }

  /* ---------- deadline hooks ---------- */

  const onFinalMinute = useCallback(() => {
    void flushNow()
  }, [flushNow])
  const onDeadline = useCallback(() => {
    void flushNow()
  }, [flushNow])

  /* ---------- artifact lifecycle surface (REM-045 frontend wiring) ---------- */

  // A fresh upload becomes the submit target and bumps the artifacts tick so
  // an open My artifacts panel re-reads server truth.
  const onArtifactStaged = useCallback((staged: StagedArtifact) => {
    setArtifact(staged)
    setArtifactsTick((t) => t + 1)
  }, [])

  // "Use for submission" on a staged row restores it as the submit target,
  // closing the reload hole where the staged chip lived only in page-local
  // state (after a reload the submit dialog wrongly claimed nothing was
  // staged while the server still had the artifact rows).
  const useArtifactRow = useCallback((row: ArtifactSummary) => {
    setArtifact({
      artifact_id: row.artifact_id,
      kind: row.kind,
      filename: row.filename,
      size_bytes: row.size_bytes,
      entry_count: null,
    })
  }, [])

  // A deleted artifact can no longer be the submit target.
  const onArtifactDeleted = useCallback((artifactId: string) => {
    setArtifact((current) => (current !== null && current.artifact_id === artifactId ? null : current))
  }, [])

  /* ---------- submission ---------- */

  function requestSubmit(confirmEmpty = false) {
    // A frozen level is fenced server-side: the page must not offer or
    // attempt a submission past the freeze (the fence already advanced).
    if (wsFrozen) return
    setSubmitConfirmEmpty(confirmEmpty)
    idemKeyRef.current = newIdempotencyKey()
    if (editable) setSubmitMode(artifact ? 'artifact' : 'compute_diff')
    setSubmitOpen(true)
  }

  async function doSubmit() {
    if (wsFrozen) return
    if (!idemKeyRef.current) idemKeyRef.current = newIdempotencyKey()
    setSubmitting(true)
    setSubmitError(null)
    setSaveStatus('submit-queued')
    const body: LevelSubmitBody = editable
      ? submitMode === 'artifact' && artifact
        ? { artifact_id: artifact.artifact_id }
        : { compute_diff: true }
      : { flags, confirm_empty: submitConfirmEmpty }
    try {
      // F-G-04: do not submit until the current draft is safely flushed to the
      // server; otherwise the graded submission would omit the latest edits.
      // The flush rides the draft controller (one-in-flight; a frozen level
      // never reaches this line).
      const flushed = await flushNow()
      if (!flushed) {
        setSaveStatus('save-failed')
        setSubmitError(
          new ApiRequestError({
            code: 'SAVE_FAILED',
            serverMessage: 'Your latest changes could not be saved. Retry the save before submitting.',
            status: 0,
            network: true,
          }),
        )
        setSubmitting(false)
        return
      }
      await submitLevelWithKey(n, body, idemKeyRef.current)
      // Acknowledged: only now clear local level data.
      await clearWorkspaceState(user?.id ?? '', n).catch(() => undefined)
      setSaveStatus('accepted')
      setSubmitOpen(false)
      await refreshOutbox()
      void queryClient.invalidateQueries({ queryKey: ['progress'] })
      void queryClient.invalidateQueries({ queryKey: ['levels'] })
      void queryClient.invalidateQueries({ queryKey: ['team-points'] })
      const progress = await fetchProgress().catch(() => null)
      const next = progress?.pointer ? nodePath(progress.pointer.level_no, progress.pointer.node) : '/dashboard'
      navigate(next, { replace: true })
    } catch (err) {
      // REM-030: network loss / offline (fetch throws or the browser reports
      // offline) enqueues the exact submission in the durable outbox with
      // its idempotency key, then surfaces the offline-saved state. The same
      // key is reused on replay so the server cannot record it twice.
      const isNetworkFailure =
        (err instanceof ApiRequestError && (err.network || err.status === 0)) ||
        (typeof navigator !== 'undefined' && !navigator.onLine)
      if (isNetworkFailure) {
        try {
          await enqueueOutboxEntry({
            levelNo: n,
            userId: user?.id ?? '',
            body,
            idempotencyKey: idemKeyRef.current,
            queuedAt: new Date().toISOString(),
          })
          await refreshOutbox()
          setSaveStatus('queued-offline')
          setSubmitOpen(false)
        } catch {
          setSaveStatus('save-failed')
        }
        return
      }
      setSaveStatus('save-failed')
      if (err instanceof ApiRequestError) {
        setSubmitError(err)
        if (err.code === 'LEVEL_ALREADY_SUBMITTED') {
          const progress = await fetchProgress().catch(() => null)
          const next = progress?.pointer ? nodePath(progress.pointer.level_no, progress.pointer.node) : '/dashboard'
          navigate(next, { replace: true })
          return
        }
        if (err.code === 'IDEMPOTENCY_CONFLICT' || err.network || err.status >= 500) {
          // Keep the same idempotency key so the retry replays this attempt.
        } else {
          idemKeyRef.current = null
        }
      }
    } finally {
      setSubmitting(false)
    }
  }

  /* ---------- editable helpers ---------- */

  function onEdit(next: string) {
    if (!activePath) return
    setEditedFiles((prev) => ({ ...prev, [activePath]: next }))
  }

  // v3.6: clipboard policy resolves ONLY from the SERVER-owned workspace
  // response (gate-validated level_no). Until that payload arrives the MOST
  // restrictive policy applies; a tampered route cannot widen it, and the
  // route level is never used as a policy input.
  const policy = useMemo(() => (ws ? resolveClipboardPolicy(ws.level_no) : restrictiveClipboardPolicy()), [ws])

  // Malpractice telemetry: a capture-phase keydown reports the devtools
  // shortcut (Ctrl+Shift+I) inside the workspace. Blocked copy/cut/paste and
  // drop telemetry rides the DOM policy listeners in useClipboardPolicyDom.
  // Best-effort only: OS-level devtools, screenshots and other gaps stay
  // invisible, exactly as the clipboard disclosure states.
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.ctrlKey && event.shiftKey && !event.altKey && !event.metaKey && (event.key === 'i' || event.key === 'I' || event.code === 'KeyI')) {
        reportMalpractice('ctrl_shift_i', { detail: 'Devtools shortcut captured in the level workspace' })
      }
    }
    window.addEventListener('keydown', onKeyDown, true)
    return () => window.removeEventListener('keydown', onKeyDown, true)
  }, [])

  const wsLease = ws?.lease ?? null
  const fullFileMap = useMemo(() => ({ ...baseFiles, ...editedFiles }), [baseFiles, editedFiles])
  const editedPaths = useMemo(() => Object.keys(editedFiles), [editedFiles])

  /* ---------- workspace lease lifecycle (v3.6 section 6.2) ---------- */

  // On workspace entry: GET /v1/workspaces for this level's descriptor, then
  // POST /v1/workspaces/lease. The stored lease feeds the autosave
  // X-Workspace-Lease header and the notify ?token=, and its
  // workspace_id/revision/state_hash are the sync descriptor source (the
  // levels response never carries those fields). Renewal rides ~60% of the
  // lease TTL; a refused renewal re-issues; unmount/revocation clears it.
  const leaseCtl = useWorkspaceLease({
    levelNo: ws && editable ? ws.level_no : null,
    enabled: Boolean(ws) && editable,
  })
  const activeLease = leaseCtl.lease
  // MINOR 8: frozen derives from the SERVER workspace status. The levels
  // workspace response carries no frozen flag; the status travels on the
  // lease record (refreshed on every renewal) and on the /v1/workspaces
  // descriptor, and the freeze banner + markFrozen read from it.
  const wsFrozen = workspaceFrozenFromView(leaseCtl)
  // Freeze is server-owned (MINOR 8). It feeds BOTH the workspace editor and
  // the legacy draft autosave: the controller latches on it, so from this
  // moment no further draft PUT can fire, even if a timer was already armed.
  frozenRef.current = wsFrozen
  useEffect(() => {
    if (wsFrozen) draftCtl.freeze()
  }, [wsFrozen, draftCtl])
  // Save-chip convergence: frozen wins over every autosave and submission
  // status, so the UI cannot show "Saved to server" (or "Submit queued")
  // next to the workspace freeze banner.
  const saveStatusFrozen = convergeDraftSaveStatus(saveStatus, wsFrozen)
  // Sync descriptor: the lease record first, the listed workspace descriptor
  // as fallback, then (only if both are absent) the optional levels fields.
  const syncWorkspaceId = activeLease?.workspace_id ?? leaseCtl.descriptor?.workspace_id ?? ws?.workspace_id ?? null
  const syncRevision = activeLease?.revision ?? leaseCtl.descriptor?.revision ?? ws?.revision ?? null
  const syncStateHash = activeLease?.state_hash ?? ws?.state_hash ?? null
  const leaseSnapshot: LeaseSnapshot | null = activeLease
    ? {
        write_epoch: activeLease.write_epoch,
        auth_version: activeLease.auth_version,
        expires_at: activeLease.lease_expires_at,
      }
    : wsLease

  // "Take server" adoption: the server document becomes the base; files that
  // match the (new) base stop counting as local edits.
  const adoptServerFiles = useCallback(
    (serverFiles: Record<string, string>) => {
      setBaseFiles((prev) => ({ ...prev, ...serverFiles }))
      setEditedFiles((prev) => {
        const next = { ...prev }
        for (const [path, content] of Object.entries(serverFiles)) {
          if (path in next && next[path] !== content) {
            // Local draft differed and lost; the losing content is already
            // archived by the sync engine, so the diff view follows the server.
            next[path] = content
          } else {
            delete next[path]
          }
        }
        return next
      })
    },
    [],
  )


  async function exportDiff() {
    const changed = Object.keys(editedFiles)
    if (changed.length === 0) return
    const blocks: { path: string; base: string | null; next: string }[] = []
    for (const path of changed) {
      let base: string | null = baseFiles[path] ?? null
      if (base === null) {
        try {
          const res = await fetchRepoFile(path, n)
          base = res.content
        } catch {
          base = null
        }
      }
      blocks.push({ path, base, next: editedFiles[path] })
    }
    const text = buildMultiFileDiff(blocks)
    if (!text) return
    const blob = new Blob([text], { type: 'text/plain' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `level${n}-changes.diff`
    a.click()
    URL.revokeObjectURL(url)
  }

  /* ---------- guard + lifecycle panels ---------- */

  if (!Number.isInteger(n) || n < 1 || n > 4) return <Navigate to="/dashboard" replace />
  if (redirect) return <Navigate to={redirect} replace />

  const wsError = workspaceQ.error instanceof ApiRequestError ? workspaceQ.error : null
  const gateBlocked =
    wsError && (wsError.code === 'TEAM_GATE_BLOCKED' || wsError.code === 'LEVEL_NOT_OPEN' || wsError.code === 'REPO_NOT_LOCKED')

  const deadlineMs = ws?.ends_at_effective ? new Date(ws.ends_at_effective).getTime() : null
  const msLeft = deadlineMs !== null && nowMs !== null ? deadlineMs - nowMs : null
  const chip = SAVE_CHIP[saveStatusFrozen]
  const outboxPanelOpen = bottomOpen && bottomTab === 'outbox'

  /* Codespace rail: the explorer toggles the primary sidebar; editable
     levels surface build and artifacts on the bottom panel, read-only
     levels surface the flag report on the right dock. */
  const railItems: RailItem[] = [
    {
      id: 'explorer',
      label: sidebarOpen ? 'Close the file explorer' : 'Open the file explorer',
      icon: FolderIcon,
      active: sidebarOpen,
      onSelect: () => setSidebarOpen((open) => !open),
    },
  ]
  if (editable) {
    railItems.push(
      {
        id: 'build',
        label: 'Build and run',
        icon: TerminalCaretIcon,
        active: bottomOpen && bottomTab === 'build',
        onSelect: () => {
          setBottomTab('build')
          setBottomOpen(true)
        },
      },
      {
        id: 'artifacts',
        label: 'My artifacts',
        icon: ReceiptIcon,
        active: bottomOpen && bottomTab === 'artifacts',
        onSelect: () => {
          setBottomTab('artifacts')
          setBottomOpen(true)
        },
      },
    )
  } else {
    railItems.push({
      id: 'report',
      label: 'Bug report flags',
      icon: FlagIcon,
      active: !dockCollapsed && dockTab === 'report',
      onSelect: () => {
        setDockTab('report')
        setDockCollapsed(false)
      },
    })
  }

  const dockTabs = editable
    ? [
        { id: 'submission' as const, label: 'Submission' },
        { id: 'details' as const, label: 'Details' },
      ]
    : [{ id: 'report' as const, label: 'Bug report' }]

  const bottomTabs = editable
    ? [
        { id: 'build' as const, label: 'Build and run' },
        { id: 'artifacts' as const, label: 'My artifacts' },
        { id: 'outbox' as const, label: 'Outbox' },
      ]
    : [{ id: 'outbox' as const, label: 'Outbox' }]

  const detailRows: Array<{ label: string; value: ReactNode }> = [
    { label: 'Option', value: ws?.repo_option ? `Option ${ws.repo_option.option_key}` : 'unassigned' },
    { label: 'Status', value: <StatusChip value={levelsQ.data?.levels.find((l) => l.level_no === n)?.status ?? null} /> },
    { label: 'Mode', value: ws?.editable ? 'editable' : 'read only' },
    { label: 'Deadline', value: ws?.ends_at_effective ? fmtDateTime(ws.ends_at_effective) : 'no deadline set' },
    { label: 'Max flags', value: String(limits.maxFlags) },
    { label: 'Max line span', value: String(limits.maxSpan) },
    { label: 'Max locations', value: String(limits.maxLocations) },
    {
      label: 'Allowed commands',
      value: editable ? String(ws?.allowed_commands?.length ?? 0) : 'not applicable',
    },
    { label: 'Workspace', value: syncWorkspaceId ?? 'lease pending' },
    { label: 'Revision', value: editable ? String(syncRevision ?? '-') : 'local only' },
  ]

  const crumbs = activePath ? activePath.split('/') : []
  const hasNotices = Boolean(restoreNotice || conflict || gateBlocked || wsError) || workspaceQ.isPending

  return (
    <div className={dockCollapsed ? 'cs-root is-dock-collapsed' : 'cs-root'}>
      {/* REM-031: skip link so keyboard users bypass the header chrome. */}
      <a
        href="#ws-main"
        className="sr-only focusable"
        style={{ position: 'absolute', left: 8, top: 8, zIndex: 50, display: 'inline-block', padding: '6px 12px', background: 'var(--panel)', border: '1px solid var(--signal)', borderRadius: 'var(--radius)' }}
      >
        Skip to workspace content
      </a>
      <EventProgressBar levels={levelsQ.data} progress={progressQ.data} nowMs={nowMs} />
      {/* Title bar: identity and state on the left, the server-derived clock
          in the middle, durability chip and actions on the right. */}
      <header className="cs-bar">
        <div className="cs-bar__id">
          <span className="exhibit-num">{`WS-${n}`}</span>
          <span className="cs-bar__title">{`Level ${n} workspace`}</span>
          {ws?.repo_option && <Chip tone="info">{`Option ${ws.repo_option.option_key}`}</Chip>}
          <StatusChip value={levelsQ.data?.levels.find((l) => l.level_no === n)?.status ?? null} />
          {ws?.editable && <Chip tone="signal">editable</Chip>}
          {ws && !ws.editable && <Chip tone="muted">read only</Chip>}
          {/* REM-030: connection state chip - online/offline in the header. */}
          <Chip tone={online ? 'ok' : 'danger'}>{online ? 'online' : 'offline'}</Chip>
        </div>
        <span className="countdown cs-bar__clock" aria-live="off">
          {msLeft === null ? '--:--:--' : msLeft <= 0 ? "Time's up" : fmtCountdown(msLeft)}
        </span>
        <div className="cs-bar__actions">
          <Chip tone={chip.tone}>{chip.label}</Chip>
          {/* REM-030: outbox badge with the pending count; opens the bottom
              panel outbox tab with retry/remove controls. */}
          {outbox.length > 0 && (
            <Button
              size="sm"
              variant={outboxPanelOpen ? 'primary' : 'ghost'}
              onClick={() => {
                setBottomTab('outbox')
                setBottomOpen(true)
              }}
              aria-expanded={outboxPanelOpen}
            >
              {`Outbox (${outbox.length}) pending`}
            </Button>
          )}
          <Button size="sm" onClick={() => navigate(`/level/${n}/explain`)}>Explain</Button>
          <Button size="sm" onClick={() => navigate(`/level/${n}/rules`)}>Rules</Button>
          <Button
            size="sm"
            onClick={() => {
              void flushNow()
              navigate('/dashboard')
            }}
          >
            Dashboard
          </Button>
          {editable && (
            <>
              <Button size="sm" onClick={() => setUploadOpen(true)} disabled={wsFrozen}>Upload artifact</Button>
              <Button
                size="sm"
                variant="primary"
                onClick={() => requestSubmit(false)}
                disabled={wsFrozen}
                aria-keyshortcuts="Control+Enter"
                title={wsFrozen ? 'The level is frozen; the server has fenced this workspace.' : undefined}
              >
                Submit level
              </Button>
            </>
          )}
        </div>
      </header>

      <EventWarnings levels={levelsQ.data} progress={progressQ.data} nowMs={nowMs} onFinalMinute={onFinalMinute} onDeadline={onDeadline} />

      {hasNotices && (
        <div className="cs-notices">
          {restoreNotice && (
            <div className="banner banner-tone-info" role="status">
              <span className="banner-title">{restoreNotice}</span>
            </div>
          )}
          {/* F-F-07/F-G-02: the two actions must offer genuinely different
              states; nothing is deleted until the user picks one. */}
          {conflict && (
            <div className="banner banner-tone-warn" role="alert">
              <span className="banner-title">Two versions of your work</span>
              <div className="small">Your browser and the server hold different drafts. Pick which one to continue with; nothing is deleted.</div>
              <div style={{ display: 'flex', gap: 8, marginTop: 8 }}>
                <Button size="sm" onClick={() => { hydrateFrom(conflict.local); setConflict(null) }}>Use this browser's draft</Button>
                <Button size="sm" onClick={() => { hydrateFrom(conflict.serverState); setConflict(null) }}>Use the server draft</Button>
              </div>
            </div>
          )}
          {gateBlocked && wsError && (
            <div className="stack">
              <div className="banner banner-tone-warn" role="alert">
                <span className="banner-title">{wsError.serverMessage}</span>
                <div className="small">The server re-checks the gate on every entry. This page will work once the gate opens.</div>
                <div style={{ marginTop: 8, display: 'flex', gap: 8 }}>
                  <Button size="sm" onClick={() => void workspaceQ.refetch()}>Check again</Button>
                  <Button size="sm" onClick={() => navigate('/dashboard')}>Dashboard</Button>
                </div>
              </div>
              {wsError.code === 'REPO_NOT_LOCKED' && (
                <div className="small muted">Your team lead locks the repository on the Level 1 explanation page.</div>
              )}
            </div>
          )}
          {wsError && !gateBlocked && (
            <ErrorBanner error={wsError} title="Could not open the workspace" onRetry={() => void workspaceQ.refetch()} />
          )}
          {!workspaceQ.isError && !ws && workspaceQ.isPending && <LoadingShell label="Opening workspace" />}
        </div>
      )}

      {ws && (
        <>
          <div className="cs-body">
            <ActivityRail items={railItems} />
            {sidebarOpen && (
              <ExplorerSidebar
                files={files}
                activePath={activePath}
                editedPaths={editable ? editedPaths : []}
                openEditors={tabs}
                onSelect={openFile}
              />
            )}
            <div className="cs-main">
              <EditorFileTabs
                tabs={tabs}
                activePath={activePath}
                editedPaths={editable ? editedPaths : []}
                onSelect={openFile}
                onClose={closeTab}
              />
              <div className="cs-crumbs">
                <span className="cs-crumbs__path">
                  {crumbs.length === 0 && <span>No file open</span>}
                  {crumbs.map((part, index) =>
                    index === crumbs.length - 1 ? (
                      <strong key={`${part}-${index}`}>{part}</strong>
                    ) : (
                      <span key={`${part}-${index}`}>{`${part}/`}</span>
                    ),
                  )}
                </span>
                <span className="cs-crumbs__spacer" />
                <div className="cs-crumbs__actions">
                  {selection && (
                    <Chip tone="info">{`selected lines ${selection.start}-${selection.end}`}</Chip>
                  )}
                  {editable && activePath && (
                    <>
                      <Chip tone={activePath in editedFiles ? 'signal' : 'muted'}>
                        {activePath in editedFiles ? 'edited' : 'unmodified'}
                      </Chip>
                      <Button size="sm" onClick={() => void exportDiff()} disabled={editedPaths.length === 0}>
                        Export my changes as .diff
                      </Button>
                    </>
                  )}
                </div>
              </div>
              {fileLoadBlocked && (
                <div className="banner banner-tone-warn" role="status" style={{ margin: '0 12px', flex: '0 0 auto' }}>
                  <div className="small">
                    {fileQ.isError
                      ? 'Could not load this file. It stays read-only until it loads.'
                      : 'Loading this file. Editing is paused until it arrives.'}
                  </div>
                </div>
              )}
              <div className="cs-surface" id="ws-main" tabIndex={-1}>
                {!activePath && (
                  <div className="cs-empty">
                    <EmptyState title="No file open" note="Choose a file from the repository tree." />
                  </div>
                )}
                {activePath && !editable && (
                  <CodeViewer
                    path={activePath}
                    content={displayContent}
                    lang={fileQ.data?.lang}
                    selection={selection}
                    onSelectionChange={setSelection}
                    clipboardPolicy={policy}
                  />
                )}
                {activePath && editable && (
                  /* v3.6 component 3: CodeMirror lifecycle editor + durable
                     revision autosave + level clipboard policy + bounded
                     command runner. doc state lives in CodeMirror; the page
                     keeps its diff/submit flow through onDocChange. */
                  <WorkspaceEditor
                    serverLevel={ws.level_no}
                    workspaceId={syncWorkspaceId}
                    revision={syncRevision}
                    stateHash={syncStateHash}
                    activePath={activePath}
                    activeContent={displayContent}
                    fileMap={fullFileMap}
                    lease={leaseSnapshot}
                    leaseToken={activeLease?.lease_token ?? null}
                    deadlineMs={ws?.ends_at_effective ? Date.parse(ws.ends_at_effective) : null}
                    frozen={wsFrozen || fileLoadBlocked}
                    allowedCommands={ws?.allowed_commands ?? null}
                    /* The server challenge_version_id keys the execution
                       allowlist + practice dispatch (CommandPanel). */
                    challengeVersionId={ws.challenge_id}
                    onDocChange={(path, content) => {
                      if (path === activePath) onEdit(content)
                    }}
                    onSave={() => void flushNow()}
                    onAdoptServerFiles={adoptServerFiles}
                    deadlineStatus={
                      nowMs === null ? { status: 'failed', attempts: 1 } : { status: 'idle', attempts: 0 }
                    }
                    onRetryDeadline={() => window.location.reload()}
                  />
                )}
              </div>
            </div>
            <WorkspaceDock
              tabs={dockTabs}
              activeTab={dockTab}
              onTab={(id) => setDockTab(id as DockTabId)}
              collapsed={dockCollapsed}
              onCollapsed={setDockCollapsed}
              width={dockWidth}
              onWidth={setDockWidth}
            >
              {editable && dockTab === 'submission' && (
                <div style={{ display: 'grid', gap: 10 }}>
                  {artifact ? (
                    <Chip tone="ok">{`staged: ${artifact.filename} (${artifact.kind})`}</Chip>
                  ) : (
                    <span className="small muted">No artifact staged yet. Submitting uses the computed draft diff. My artifacts reuses one staged earlier.</span>
                  )}
                  <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                    <Button
                      size="sm"
                      variant="primary"
                      onClick={() => requestSubmit(false)}
                      disabled={wsFrozen}
                      title={wsFrozen ? 'The level is frozen; the server has fenced this workspace.' : undefined}
                    >
                      Submit level
                    </Button>
                    <Button size="sm" onClick={() => setUploadOpen(true)} disabled={wsFrozen}>Upload artifact</Button>
                  </div>
                  <Button size="sm" variant="ghost" onClick={() => { setBottomTab('artifacts'); setBottomOpen(true) }}>
                    Open my artifacts
                  </Button>
                  <div className="notice-inline small">
                    Submitting locks this level: the server takes the latest saved draft or your staged artifact and you
                    cannot return to this level afterwards.
                  </div>
                </div>
              )}
              {editable && dockTab === 'details' && (
                <div className="cs-facts">
                  {detailRows.map((row) => (
                    <div key={row.label} className="cs-facts__row">
                      <span>{row.label}</span>
                      <strong>{row.value}</strong>
                    </div>
                  ))}
                </div>
              )}
              {!editable && dockTab === 'report' && (
                <FlagPanel
                  levelNo={n === 2 ? 2 : 1}
                  files={files}
                  activePath={activePath}
                  selection={selection}
                  limits={limits}
                  flags={flags}
                  onFlagsChange={setFlags}
                  onSubmit={(confirmEmpty) => requestSubmit(confirmEmpty)}
                  submitting={submitting}
                  submitError={submitError}
                />
              )}
            </WorkspaceDock>
          </div>

          <BottomPanel
            open={bottomOpen}
            onOpen={setBottomOpen}
            tabs={bottomTabs}
            activeTab={bottomTab}
            onTab={(id) => setBottomTab(id as BottomTabId)}
          >
            {editable && bottomTab === 'build' && (
              <BuildPanel runnerEnabled={configQ.data ? configQ.data.runner_enabled : null} />
            )}
            {editable && bottomTab === 'artifacts' && (
              <ArtifactsPanel
                open={true}
                levelNo={n}
                refreshTick={artifactsTick}
                submitTargetId={artifact?.artifact_id ?? null}
                onUseForSubmission={useArtifactRow}
                onDeleted={onArtifactDeleted}
              />
            )}
            {bottomTab === 'outbox' && (
              <div role="region" aria-label="Offline submission outbox" style={{ display: 'grid', gap: 8 }}>
                <span className="banner-title">{`Saved offline - ${outbox.length} submission${outbox.length === 1 ? '' : 's'} waiting for a connection`}</span>
                {outbox.length === 0 && (
                  <span className="small muted">No queued submissions. A submission that loses its connection while sending lands here with its attempt id.</span>
                )}
                <ul style={{ margin: 0, paddingLeft: 18 }}>
                  {outbox.map((entry) => (
                    <li key={entry.idempotencyKey} className="small">
                      {`Level ${entry.levelNo} queued ${fmtDateTime(entry.queuedAt)}`}
                    </li>
                  ))}
                </ul>
                {outbox.length > 0 && (
                  <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
                    <Button size="sm" variant="primary" disabled={draining || !online} onClick={() => void retryQueued()}>
                      {draining ? 'Submitting...' : 'Retry now'}
                    </Button>
                    {outbox.map((entry) => (
                      <Button key={entry.idempotencyKey} size="sm" onClick={() => void removeQueued(entry)} aria-label={`Discard queued level ${entry.levelNo} submission`}>
                        {`Discard L${entry.levelNo}`}
                      </Button>
                    ))}
                    <span className="muted small">
                      {online ? 'Connection is back; retry submits with the same attempt id.' : 'Retries start automatically when the connection returns.'}
                    </span>
                  </div>
                )}
              </div>
            )}
          </BottomPanel>

          <CodespaceStatusBar
            left={
              <>
                <span className="cs-status__item"><strong>{`WS-${n}`}</strong></span>
                {ws?.repo_option && (
                  <span className="cs-status__item">{`option ${ws.repo_option.option_key}`}</span>
                )}
                {editable && (
                  <span className="cs-status__item">{`revision ${syncRevision ?? 'lease pending'}`}</span>
                )}
                {!editable && (
                  <span className="cs-status__item">{`max flags ${limits.maxFlags}`}</span>
                )}
                <span className={`cs-status__item ${online ? 'is-online' : 'is-offline'}`}>
                  {online ? 'online' : 'offline'}
                </span>
              </>
            }
            right={
              <span className="cs-status__item cs-status__aux">
                {ws?.ends_at_effective ? `level closes ${fmtDateTime(ws.ends_at_effective)}` : 'no deadline set'}
              </span>
            }
          />
        </>
      )}

      <UploadDialog open={uploadOpen} levelNo={n} onClose={() => setUploadOpen(false)} onStaged={onArtifactStaged} />

      <ConfirmModal
        open={submitOpen}
        title={editable ? 'Submit this level?' : 'Submit your flags?'}
        confirmLabel={submitting ? 'Submitting...' : 'Submit'}
        cancelLabel="Not yet"
        onConfirm={() => void doSubmit()}
        onCancel={() => {
          if (!submitting) {
            setSubmitOpen(false)
            setSubmitError(null)
          }
        }}
        busy={submitting}
      >
        {editable ? (
          <div style={{ display: 'grid', gap: 8 }}>
            <p style={{ margin: 0 }}>You cannot return to this level after submitting.</p>
            <label style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
              <input
                type="radio"
                name="bhctf-submit-mode"
                checked={submitMode === 'compute_diff'}
                onChange={() => setSubmitMode('compute_diff')}
              />
              Submit the computed diff of my saved edits (recommended)
            </label>
            <label style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
              <input
                type="radio"
                name="bhctf-submit-mode"
                checked={submitMode === 'artifact'}
                onChange={() => setSubmitMode('artifact')}
                disabled={!artifact}
              />
              Submit the staged artifact{artifact ? `: ${artifact.filename}` : ' (stage one via Upload artifact)'}
            </label>
          </div>
        ) : (
          <p style={{ margin: 0 }}>
            {submitConfirmEmpty
              ? 'You are submitting with zero flags. An empty submission is recorded exactly as it is; it is not filled in later.'
              : `You are submitting ${flags.length} flag${flags.length === 1 ? '' : 's'}. You cannot return to this level after submitting.`}
          </p>
        )}
        {submitError && <ErrorBanner error={submitError} title="Submission problem" />}
        {submitError && (submitError.network || submitError.status >= 500 || submitError.code === 'IDEMPOTENCY_CONFLICT') && (
          <div className="small muted">Retrying keeps the same attempt id, so the server cannot record it twice.</div>
        )}
      </ConfirmModal>

      <span className="sr-only" aria-live="polite">
        {chip.label}
      </span>
    </div>
  )

  function hydrateFrom(state: WorkspacePersistedState) {
    if (state.flags) setFlags(state.flags)
    if (state.files) setEditedFiles(state.files)
    if (state.tabs.length > 0) setTabs(state.tabs)
    if (state.activePath) setActivePath(state.activePath)
    if (state.selection) setSelection(state.selection)
  }
}
