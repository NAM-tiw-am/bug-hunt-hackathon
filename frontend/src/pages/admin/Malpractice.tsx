import { useEffect, useMemo, useState } from 'react'
import { useInfiniteQuery, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, ApiRequestError } from '../../lib/api'
import type { AuditEntry } from '../../lib/types'
import { fmtDateTime } from '../../lib/format'
import { Panel, Button, Field, Chip, EmptyState, StatusChip } from '../../ui/components'
import { Modal, ConfirmDialog, useToast } from '../../admin/ui'
import { useSelectedEvent } from '../../admin/SelectedEvent'
import { useAuth } from '../../lib/auth'
import { adminErrorText, needsStepUp, StepUpGateHint, StepUpPanel, useStepUpWindow } from '../../components/StepUp'
import {
  INCIDENT_SEVERITIES,
  INCIDENT_STATUSES,
  STATUS_TRANSITIONS,
  isIncidentStatus,
  type IncidentSeverity,
  type IncidentStatus,
} from '../../admin/incident-status'

/* ------------ API payload shapes (verified against admin_malpractice.py) ------------ */

interface IncidentSummary {
  id: string
  eventId: string
  teamId: string
  teamName: string
  participantId: string | null
  participantName: string | null
  type: string
  timestamp: string
  roundId: string | null
  roundName: string | null
  severity: IncidentSeverity
  status: IncidentStatus
  warningIssued: boolean
  penaltyApplied: boolean
}

interface IncidentDetail extends IncidentSummary {
  events: { id: string; timestamp: string; kind: string; detail: string; actorId: string | null }[]
  notes: { id: string; timestamp: string; admin: string; body: string }[]
}

interface IncidentListResponse {
  incidents: IncidentSummary[]
  total: number
  limit: number
  offset: number
}

interface AdminTeam {
  id: string
  name: string
  member_count: number
}

const PAGE_SIZE = 50

function sevTone(s: IncidentSeverity): 'ok' | 'warn' | 'danger' | 'muted' {
  if (s === 'critical' || s === 'high') return 'danger'
  if (s === 'medium') return 'warn'
  return 'muted'
}

export default function Malpractice() {
  const [tab, setTab] = useState<'incidents' | 'activity'>('incidents')
  return (
    <div className="stack-lg">
      <div className="admin-page-head">
        <div>
          <span className="exhibit-num">INTEGRITY</span>
          <h1 className="display admin-page-title">Malpractice &amp; Activity</h1>
          <p className="muted small" style={{ marginTop: 6, maxWidth: '72ch' }}>
            Detections are alerts requiring human review, not proof of cheating. Status transitions follow the
            server-enforced matrix, warnings are one per incident, and a penalty requires an admin with a fresh
            password confirmation on a confirmed incident.
          </p>
        </div>
      </div>
      <div className="tabs" role="tablist">
        <button role="tab" aria-selected={tab === 'incidents'} className={`tab ${tab === 'incidents' ? 'active' : ''}`} onClick={() => setTab('incidents')}>Incidents</button>
        <button role="tab" aria-selected={tab === 'activity'} className={`tab ${tab === 'activity' ? 'active' : ''}`} onClick={() => setTab('activity')}>Admin activity log</button>
      </div>
      {tab === 'incidents' && <IncidentsPanel />}
      {tab === 'activity' && <ActivityPanel />}
    </div>
  )
}

function useEventTypeOptions() {
  const q = useQuery({
    queryKey: ['malpractice-event-types'],
    queryFn: () => api<{ types: { value: string; label: string }[] }>('/v1/admin/malpractice/event-types'),
    staleTime: 300_000,
  })
  const options = q.data?.types ?? []
  function label(value: string): string {
    return options.find((t) => t.value === value)?.label ?? value.replaceAll('_', ' ')
  }
  return { q, options, label }
}

function IncidentsPanel() {
  const { user } = useAuth()
  const queryClient = useQueryClient()
  const toast = useToast()
  const isAdmin = user?.role === 'admin'

  // Shared selection (F2): this page reads and writes the console-wide event
  // choice, so the shell badge follows the event under review here.
  const { events, eventId, setEventId, isLoading: eventsLoading } = useSelectedEvent()

  const [typeFilter, setTypeFilter] = useState('')
  const [statusFilter, setStatusFilter] = useState('')
  const [sevFilter, setSevFilter] = useState('')
  const [teamFilter, setTeamFilter] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [openId, setOpenId] = useState<string | null>(null)
  const [note, setNote] = useState('')
  const [penaltyFor, setPenaltyFor] = useState<IncidentDetail | null>(null)
  const [penaltyAmount, setPenaltyAmount] = useState('5')
  const [penaltyReason, setPenaltyReason] = useState('')
  const [confirmPenalty, setConfirmPenalty] = useState(false)
  const [stepUpUntil, setStepUpUntil] = useState<number | null>(null)
  const { nowMs, elevated } = useStepUpWindow(stepUpUntil)

  const typesQ = useEventTypeOptions()
  const teamsQ = useQuery({
    queryKey: ['admin-teams', eventId],
    queryFn: () => api<{ teams: AdminTeam[] }>(`/v1/admin/events/${eventId}/teams`),
    enabled: !!eventId,
  })

  const incidentsQ = useInfiniteQuery({
    queryKey: ['admin-incidents', eventId, typeFilter, statusFilter, sevFilter, teamFilter],
    queryFn: ({ pageParam }) =>
      api<IncidentListResponse>(
        `/v1/admin/events/${eventId}/incidents?limit=${PAGE_SIZE}&offset=${pageParam}` +
          (typeFilter ? `&type=${encodeURIComponent(typeFilter)}` : '') +
          (statusFilter ? `&status=${encodeURIComponent(statusFilter)}` : '') +
          (sevFilter ? `&severity=${encodeURIComponent(sevFilter)}` : '') +
          (teamFilter ? `&team_id=${encodeURIComponent(teamFilter)}` : ''),
      ),
    enabled: !!eventId,
    initialPageParam: 0,
    getNextPageParam: (lastPage) =>
      lastPage.offset + lastPage.incidents.length < lastPage.total ? lastPage.offset + lastPage.incidents.length : undefined,
    // Polling refetches every loaded page, and offset pages can duplicate or
    // skip a row when incidents shift between pages mid-walk. Accepted at
    // console scale (merge review F5); the audit streams below already use
    // cursor pagination if this surface ever needs the same hardening.
    refetchInterval: 20_000,
  })

  useEffect(() => {
    setTypeFilter('')
    setStatusFilter('')
    setSevFilter('')
    setTeamFilter('')
    setOpenId(null)
    setError(null)
  }, [eventId])

  const incidents = useMemo(
    () => incidentsQ.data?.pages.flatMap((p) => p.incidents) ?? [],
    [incidentsQ.data],
  )
  const total = incidentsQ.data?.pages[0]?.total ?? 0

  const detailQ = useQuery({
    queryKey: ['admin-incident', openId],
    queryFn: () => api<IncidentDetail>(`/v1/admin/incidents/${openId}`),
    enabled: !!openId,
  })
  const current: IncidentDetail | null = openId ? (detailQ.data ?? null) : null

  function showError(err: unknown) {
    if (needsStepUp(err)) setStepUpUntil(null)
    setError(err instanceof ApiRequestError ? adminErrorText(err) : 'The operation failed.')
  }

  async function run(fn: () => Promise<void>) {
    setBusy(true)
    setError(null)
    try {
      await fn()
    } catch (err) {
      showError(err)
    } finally {
      setBusy(false)
    }
  }

  async function refreshAll() {
    await queryClient.invalidateQueries({ queryKey: ['admin-incidents', eventId] })
    if (openId) await queryClient.invalidateQueries({ queryKey: ['admin-incident', openId] })
    await queryClient.invalidateQueries({ queryKey: ['admin-audit'] })
  }

  async function changeStatus(incident: IncidentDetail, next: IncidentStatus) {
    await run(async () => {
      await api(`/v1/admin/incidents/${incident.id}/status`, {
        method: 'PATCH',
        body: { status: next },
      })
      toast.push({ kind: 'info', title: `Marked ${next.replaceAll('_', ' ')}` })
      await refreshAll()
    })
  }

  async function addNote(incident: IncidentDetail) {
    await run(async () => {
      await api(`/v1/admin/incidents/${incident.id}/notes`, { method: 'POST', body: { body: note.trim() } })
      setNote('')
      toast.push({ kind: 'success', title: 'Note added' })
      await refreshAll()
    })
  }

  async function issueWarning(incident: IncidentDetail) {
    await run(async () => {
      await api(`/v1/admin/incidents/${incident.id}/warning`, {
        method: 'POST',
        body: { body: `Warning issued to ${incident.teamName}.` },
      })
      toast.push({ kind: 'warning', title: 'Warning issued' })
      await refreshAll()
    })
  }

  const amt = Number(penaltyAmount)
  const penaltyValid =
    !!penaltyFor &&
    penaltyAmount.trim() !== '' &&
    !Number.isNaN(amt) &&
    amt > 0 &&
    /^\d+(\.\d{1,2})?$/.test(penaltyAmount.trim()) &&
    penaltyReason.trim().length >= 3 &&
    penaltyReason.trim().length <= 2000

  async function applyPenalty() {
    if (!penaltyFor || !penaltyValid) return
    await run(async () => {
      await api<{ ok: boolean; penalty_points: number; status: string }>(`/v1/admin/incidents/${penaltyFor.id}/penalty`, {
        method: 'POST',
        body: { amount: amt, reason: penaltyReason.trim(), confirm: true },
      })
      toast.push({ kind: 'critical', title: 'Penalty applied', body: penaltyFor.teamName })
      setConfirmPenalty(false)
      setPenaltyFor(null)
      setPenaltyReason('')
      await refreshAll()
    })
  }

  return (
    <>
      {!eventId && eventsLoading && <p className="muted small">Loading events.</p>}
      {!eventId && !eventsLoading && <EmptyState title="Select an event" note="Incidents are scoped to one event." />}
      {eventId && (
        <Panel title="Incidents" actions={<Chip tone="signal" size="lg">auto-refresh 20s</Chip>}>
          {isAdmin && (
            <StepUpPanel
              stepUpUntil={stepUpUntil}
              onStepUp={setStepUpUntil}
              nowMs={nowMs}
              note="Applying a malpractice penalty requires admin access and a fresh password confirmation, valid for five minutes."
            />
          )}
          {error && <div className="banner banner-tone-danger" role="alert">{error}</div>}
          <div className="admin-toolbar">
            <div className="select-wrap"><select className="select" aria-label="Select event" value={eventId} onChange={(e) => setEventId(e.target.value)}><option value="" disabled>Select event</option>{events.map((e) => <option key={e.id} value={e.id}>{e.name} ({e.status})</option>)}</select></div>
            <div className="select-wrap"><select className="select" aria-label="Filter by type" value={typeFilter} onChange={(e) => setTypeFilter(e.target.value)}><option value="">All event types</option>{typesQ.options.map((t) => <option key={t.value} value={t.value}>{t.label}</option>)}</select></div>
            <div className="select-wrap"><select className="select" aria-label="Filter by status" value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}><option value="">All statuses</option>{INCIDENT_STATUSES.map((s) => <option key={s} value={s}>{s.replaceAll('_', ' ')}</option>)}</select></div>
            <div className="select-wrap"><select className="select" aria-label="Filter by severity" value={sevFilter} onChange={(e) => setSevFilter(e.target.value)}><option value="">All severities</option>{INCIDENT_SEVERITIES.map((s) => <option key={s} value={s}>{s}</option>)}</select></div>
            <div className="select-wrap"><select className="select" aria-label="Filter by team" value={teamFilter} onChange={(e) => setTeamFilter(e.target.value)}><option value="">All teams</option>{(teamsQ.data?.teams ?? []).map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}</select></div>
          </div>

          {incidentsQ.isLoading && <p className="muted small">Loading incidents.</p>}
          {incidentsQ.isError && <ErrorInline error={incidentsQ.error} onRetry={() => void incidentsQ.refetch()} />}
          {incidentsQ.data && incidents.length === 0 && (
            <EmptyState title="No incidents" note="No suspicious activity matches these filters. Participant telemetry arrives here automatically." />
          )}
          {incidents.length > 0 && (
            <div className="table-scroll">
              <table className="table">
                <caption className="sr-only">Malpractice incidents, showing {incidents.length} of {total}</caption>
                <thead><tr><th scope="col">Team</th><th scope="col">Participant</th><th scope="col">Event</th><th scope="col">Timestamp</th><th scope="col">Round</th><th scope="col">Severity</th><th scope="col">Status</th><th scope="col">Actions</th></tr></thead>
                <tbody>
                  {incidents.map((i) => (
                    <tr key={i.id}>
                      <td className="small">{i.teamName}</td>
                      <td className="small">{i.participantName ?? '-'}</td>
                      <td className="small">{typesQ.label(i.type)}</td>
                      <td className="mono small">{fmtDateTime(i.timestamp)}</td>
                      <td className="small">{i.roundName ?? '-'}</td>
                      <td><Chip tone={sevTone(i.severity)}>{i.severity}</Chip></td>
                      <td><StatusChip value={i.status} /></td>
                      <td><Button size="sm" onClick={() => setOpenId(i.id)}>Open</Button></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {incidentsQ.hasNextPage && (
            <div style={{ marginTop: 10 }}>
              <Button size="sm" disabled={incidentsQ.isFetchingNextPage} onClick={() => void incidentsQ.fetchNextPage()}>
                {incidentsQ.isFetchingNextPage ? 'Loading' : `Load more (${incidents.length} of ${total})`}
              </Button>
            </div>
          )}
        </Panel>
      )}

      {current && (
        <Modal title={`Incident: ${current.teamName}`} onClose={() => setOpenId(null)} wide actions={<Button onClick={() => setOpenId(null)}>Close</Button>}>
          {detailQ.isLoading && <p className="muted small">Loading incident detail.</p>}
          {detailQ.isError && <ErrorInline error={detailQ.error} onRetry={() => void detailQ.refetch()} />}
          {detailQ.data && (
            <>
              <div className="kv-grid" style={{ marginBottom: 12 }}>
                <div className="panel-2" style={{ padding: 10 }}><span className="overline">Participant</span><div className="small">{current.participantName ?? '-'}</div></div>
                <div className="panel-2" style={{ padding: 10 }}><span className="overline">Event</span><div className="small">{typesQ.label(current.type)}</div></div>
                <div className="panel-2" style={{ padding: 10 }}><span className="overline">Timestamp</span><div className="small mono">{fmtDateTime(current.timestamp)}</div></div>
                <div className="panel-2" style={{ padding: 10 }}><span className="overline">Round</span><div className="small">{current.roundName ?? '-'}</div></div>
                <div className="panel-2" style={{ padding: 10 }}><span className="overline">Warning</span><div className="small">{current.warningIssued ? 'issued' : 'none'}</div></div>
                <div className="panel-2" style={{ padding: 10 }}><span className="overline">Penalty</span><div className="small">{current.penaltyApplied ? 'applied' : 'none'}</div></div>
              </div>

              <span className="overline" style={{ display: 'block', marginBottom: 6 }}>Status</span>
              <div style={{ display: 'inline-flex', gap: 6, flexWrap: 'wrap', marginBottom: 12 }}>
                {(isIncidentStatus(current.status) ? STATUS_TRANSITIONS[current.status] : []).map((s) => (
                  <Button key={s} size="sm" disabled={busy} onClick={() => void changeStatus(current, s)}>{s.replaceAll('_', ' ')}</Button>
                ))}
                {(isIncidentStatus(current.status) ? STATUS_TRANSITIONS[current.status] : []).length === 0 && <span className="muted small">Terminal status: no further transitions.</span>}
              </div>

              <span className="overline" style={{ display: 'block', marginBottom: 6 }}>Event history</span>
              <div className="ruled" style={{ maxHeight: 200, overflowY: 'auto', marginBottom: 12 }}>
                {current.events.length === 0 ? <p className="muted small" style={{ padding: '8px 0' }}>No recorded events.</p> : current.events.map((e) => <div key={e.id} className="kv-row"><span className="mono small muted">{fmtDateTime(e.timestamp)}</span><span className="small"><span className="mono" style={{ color: 'var(--signal)' }}>{e.kind}</span> {e.detail}</span></div>)}
              </div>

              <span className="overline" style={{ display: 'block', marginBottom: 6 }}>Notes</span>
              <div className="ruled" style={{ maxHeight: 160, overflowY: 'auto', marginBottom: 8 }}>
                {current.notes.length === 0 ? <p className="muted small" style={{ padding: '8px 0' }}>No notes.</p> : current.notes.map((n) => <div key={n.id} className="kv-row"><span className="mono small muted">{fmtDateTime(n.timestamp)} {'·'} {n.admin}</span><span className="small">{n.body}</span></div>)}
              </div>
              <div style={{ display: 'flex', gap: 8, marginBottom: 12, flexWrap: 'wrap' }}>
                <input
                  className="input"
                  style={{ flex: '1 1 200px' }}
                  placeholder="Add a note (1 to 2000 characters)"
                  aria-label="Add note"
                  maxLength={2000}
                  value={note}
                  onChange={(e) => setNote(e.target.value)}
                />
                <Button size="sm" disabled={busy || note.trim().length === 0} onClick={() => void addNote(current)}>Add note</Button>
              </div>

              <div style={{ display: 'inline-flex', gap: 8, flexWrap: 'wrap' }}>
                <Button size="sm" disabled={busy || current.warningIssued} onClick={() => void issueWarning(current)}>
                  {current.warningIssued ? 'Warning issued' : 'Issue warning'}
                </Button>
                {isAdmin ? (
                  current.penaltyApplied ? (
                    <Button size="sm" variant="danger" disabled>Penalty applied</Button>
                  ) : (
                    <span style={{ display: 'inline-flex', gap: 8, alignItems: 'center' }}>
                      <Button size="sm" variant="danger" disabled={busy} onClick={() => { setPenaltyFor(current); setPenaltyAmount('5'); setPenaltyReason(''); setConfirmPenalty(false) }}>Apply penalty</Button>
                      {!elevated && <StepUpGateHint />}
                    </span>
                  )
                ) : (
                  <span className="muted small">Penalties are admin-only; organizers confirm and dismiss.</span>
                )}
              </div>
              {current.status !== 'confirmed' && !current.penaltyApplied && (
                <p className="muted small" style={{ marginTop: 8 }}>The server accepts a penalty only after the incident status is confirmed and a stage is linked.</p>
              )}
            </>
          )}
        </Modal>
      )}

      {penaltyFor && (
        <Modal title="Apply malpractice penalty" onClose={() => setPenaltyFor(null)} wide actions={<><Button onClick={() => setPenaltyFor(null)}>Cancel</Button><Button variant="primary" disabled={!penaltyValid || !elevated || penaltyFor.status !== 'confirmed'} onClick={() => setConfirmPenalty(true)}>Review</Button></>}>
          <p className="muted small" style={{ marginTop: 0 }}>Penalty is applied only after this confirmation. It appends a score-ledger penalty entry, marks the incident action taken, and is audited.</p>
          <div className="stack" style={{ gap: 12 }}>
            {penaltyFor.status !== 'confirmed' && (
              <div className="banner banner-tone-warn" role="status">
                <span className="banner-title">Confirm the incident first</span>
                <div className="small">Move the status to confirmed (button above) before applying a penalty.</div>
              </div>
            )}
            {!elevated && <div className="banner banner-tone-warn"><div className="small">Confirm your identity in the step-up panel above to enable the penalty.</div></div>}
            <Field label="Penalty amount" htmlFor="pen-amt" required hint="Positive number, up to two decimal places.">
              <input id="pen-amt" className="input mono" type="number" min={0} step="0.01" value={penaltyAmount} onChange={(e) => setPenaltyAmount(e.target.value)} />
            </Field>
            <Field label="Reason" htmlFor="pen-reason" required hint={`${penaltyReason.trim().length}/2000 (3 to 2000 characters)`}>
              <textarea id="pen-reason" className="textarea" maxLength={2000} value={penaltyReason} onChange={(e) => setPenaltyReason(e.target.value)} />
            </Field>
            <div className="panel-2" style={{ padding: 10 }}><span className="overline">Team</span><div className="small">{penaltyFor.teamName}</div></div>
          </div>
          {confirmPenalty && penaltyValid && (
            <ConfirmDialog
              title="Confirm penalty"
              danger
              confirmLabel="Apply penalty"
              message={`Apply -${amt.toFixed(2)} to ${penaltyFor.teamName}? This appends a permanent score-ledger entry and an audit record, and cannot be undone.`}
              onCancel={() => setConfirmPenalty(false)}
              onConfirm={() => void applyPenalty()}
            />
          )}
        </Modal>
      )}
    </>
  )
}

function ErrorInline({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  return (
    <div className="banner banner-tone-danger" role="alert">
      <span className="banner-title">{error instanceof ApiRequestError ? error.serverMessage : 'Request failed.'}</span>
      {onRetry && (
        <div style={{ marginTop: 6 }}>
          <Button size="sm" onClick={onRetry}>Retry</Button>
        </div>
      )}
    </div>
  )
}

interface AuditPage {
  entries: AuditEntry[]
  next_cursor: string | null
  total: number
}

const AUDIT_PAGE_SIZE = 50

function ActivityPanel() {
  const [actionFilter, setActionFilter] = useState('')

  // Admin actions live in two families: every incident.* action (status
  // changes, notes, warnings) and the malpractice penalty. Telemetry receipts
  // (malpractice.event_received) are never fetched at all: one receipt per
  // accepted telemetry POST would drown this feed within minutes of a live
  // event. The server narrows by action prefix / exact action (bind-safe
  // action_prefix param) and the client merges the two cursor-paginated
  // streams newest-first; walking the cursor keeps older actions reachable.
  const incidentsQ = useInfiniteQuery({
    queryKey: ['admin-audit', 'incident-actions'],
    queryFn: ({ pageParam }) =>
      api<AuditPage>(
        `/v1/admin/audit?limit=${AUDIT_PAGE_SIZE}&action_prefix=incident.` +
          (pageParam ? `&cursor=${encodeURIComponent(pageParam)}` : ''),
      ),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    refetchInterval: 30_000,
  })
  const penaltiesQ = useInfiniteQuery({
    queryKey: ['admin-audit', 'penalty-actions'],
    queryFn: ({ pageParam }) =>
      api<AuditPage>(
        `/v1/admin/audit?limit=${AUDIT_PAGE_SIZE}&action=malpractice.penalty_applied` +
          (pageParam ? `&cursor=${encodeURIComponent(pageParam)}` : ''),
      ),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    refetchInterval: 30_000,
  })

  const rows = useMemo(() => {
    const merged = [
      ...(incidentsQ.data?.pages.flatMap((p) => p.entries) ?? []),
      ...(penaltiesQ.data?.pages.flatMap((p) => p.entries) ?? []),
    ].sort((a, b) => b.seq - a.seq)
    if (!actionFilter.trim()) return merged
    const needle = actionFilter.trim().toLowerCase()
    return merged.filter((a) => a.action.toLowerCase().includes(needle))
  }, [incidentsQ.data, penaltiesQ.data, actionFilter])

  const hasMore = Boolean(incidentsQ.hasNextPage || penaltiesQ.hasNextPage)
  const loadingMore = Boolean(incidentsQ.isFetchingNextPage || penaltiesQ.isFetchingNextPage)
  const initialLoading = Boolean(incidentsQ.isLoading || penaltiesQ.isLoading)
  const anyError = incidentsQ.error ?? penaltiesQ.error

  function loadMore() {
    if (incidentsQ.hasNextPage) void incidentsQ.fetchNextPage()
    if (penaltiesQ.hasNextPage) void penaltiesQ.fetchNextPage()
  }

  return (
    <Panel title="Admin activity log" actions={<Chip tone="muted">admin actions only, telemetry excluded</Chip>}>
      <div className="admin-toolbar">
        <input className="input" style={{ width: 220 }} placeholder="Filter by action substring" aria-label="Filter activity by action" value={actionFilter} onChange={(e) => setActionFilter(e.target.value)} />
      </div>
      {initialLoading && <p className="muted small">Loading audit log.</p>}
      {anyError && <ErrorInline error={anyError} onRetry={() => { void incidentsQ.refetch(); void penaltiesQ.refetch() }} />}
      {!initialLoading && rows.length === 0 && (
        <EmptyState title="No incident activity" note="Status changes, notes, warnings and penalties appear here as staff take them. Telemetry receipts stay on the incidents table, not in this log." />
      )}
      {rows.length > 0 && (
        <div className="table-scroll">
          <table className="table">
            <caption className="sr-only">Incident audit entries, newest first</caption>
            <thead><tr><th scope="col">Seq</th><th scope="col">Time</th><th scope="col">Actor</th><th scope="col">Action</th><th scope="col">Entity</th><th scope="col">Details</th></tr></thead>
            <tbody>
              {rows.map((a) => (
                <tr key={a.seq}>
                  <td className="mono small">{a.seq}</td>
                  <td className="mono small">{fmtDateTime(a.ts)}</td>
                  <td className="mono small">{a.actor_role}</td>
                  <td className="mono small" style={{ color: 'var(--signal)' }}>{a.action}</td>
                  <td className="mono small" style={{ maxWidth: 200, wordBreak: 'break-all' }}>{a.entity_type}:{a.entity_id ? a.entity_id.slice(0, 13) : '-'}</td>
                  <td className="small" style={{ maxWidth: 320, wordBreak: 'break-all' }}>{typeof a.details === 'string' ? a.details : a.details ? JSON.stringify(a.details) : '-'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {hasMore && (
        <div style={{ marginTop: 10 }}>
          <Button size="sm" disabled={loadingMore} onClick={loadMore}>
            {loadingMore ? 'Loading' : 'Load older actions'}
          </Button>
        </div>
      )}
    </Panel>
  )
}
