// Malpractice and incidents: the live organizer view of the incident workflow
// (backend/app/routers/admin_malpractice.py). Every read and write goes through
// the real API; nothing here mutates local storage.
//
// Role/step-up contract mirrored from the backend:
//   GET  /v1/admin/malpractice/event-types          organizer | admin
//   GET  /v1/admin/events/{id}/incidents             organizer | admin (filters server-side)
//   GET  /v1/admin/incidents/{id}                    organizer | admin
//   PATCH /v1/admin/incidents/{id}/status            organizer | admin (state machine, no reason field)
//   POST /v1/admin/incidents/{id}/notes              organizer | admin (body 1..2000)
//   POST /v1/admin/incidents/{id}/warning            organizer | admin (body 1..2000)
//   POST /v1/admin/incidents/{id}/penalty            admin + step-up + confirm:true
//                                                    (status must be confirmed, stage attached)
//
// The penalty appends an append-only ledger entry (reason MALPRACTICE) and
// moves the incident to action_taken; the backend reports snapshot_refresh_queued
// when the stage is already published.

import { useState } from 'react'
import { useInfiniteQuery, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, ApiRequestError } from '../../lib/api'
import { useAuth } from '../../lib/auth'
import {
  SEVERITIES,
  STATUSES,
  type AdminTeam,
  type IncidentDetail,
  type IncidentSeverity,
  type IncidentStatus,
  type IncidentStatusResponse,
  type IncidentsResponse,
  type MalpracticeEventTypesResponse,
  type PenaltyResponse,
  type Role,
} from '../../lib/types'
import { fmtDateTime } from '../../lib/format'
import {
  Button,
  Chip,
  ConfirmButton,
  EmptyState,
  ErrorBanner,
  Field,
  LoadingShell,
  Panel,
  StatusChip,
} from '../../ui/components'
import { Modal } from '../../admin/ui'
import { useSelectedEvent } from '../../admin/SelectedEvent'
import { PAGE_SIZES, pointsInputValid } from '../../admin/helpers'
import { LIVE_POLL_MS } from '../../admin/useAdminLive'
import { adminErrorText, needsStepUp, StepUpGateHint, StepUpPanel, useStepUpWindow } from '../../components/StepUp'

/* Incident status machine exactly as admin_malpractice.py enforces it
   (STATUS_TRANSITIONS). A status change is only offered when the server would
   accept it; the server remains the enforcement point. */
const STATUS_TRANSITIONS: Record<IncidentStatus, IncidentStatus[]> = {
  new: ['under_review', 'dismissed'],
  under_review: ['confirmed', 'dismissed'],
  confirmed: ['under_review', 'dismissed'],
  dismissed: ['under_review'],
  action_taken: [],
}

// Review fix (wave 4, cycle 1): single-sourced from lib/types.ts instead of
// re-declaring the vocabulary here.

/** Max points a penalty may carry (PenaltyIn: Decimal gt 0, le 99999999.99, 2dp). */
const PENALTY_MAX = 99999999.99

function statusLabel(s: IncidentStatus): string {
  return s.replaceAll('_', ' ')
}

function sevTone(s: IncidentSeverity): 'ok' | 'warn' | 'danger' | 'muted' {
  if (s === 'critical' || s === 'high') return 'danger'
  if (s === 'medium') return 'warn'
  return 'muted'
}

/* ---------- API helpers (exported for render tests) ---------- */

export function setIncidentStatus(
  incidentId: string,
  status: IncidentStatus,
  severity?: IncidentSeverity,
): Promise<IncidentStatusResponse> {
  return api<IncidentStatusResponse>(`/v1/admin/incidents/${incidentId}/status`, {
    method: 'PATCH',
    body: severity ? { status, severity } : { status },
  })
}

export function postIncidentNote(incidentId: string, body: string): Promise<{ ok: boolean }> {
  return api<{ ok: boolean }>(`/v1/admin/incidents/${incidentId}/notes`, {
    method: 'POST',
    body: { body },
  })
}

export function postIncidentWarning(incidentId: string, body: string): Promise<{ ok: boolean }> {
  return api<{ ok: boolean }>(`/v1/admin/incidents/${incidentId}/warning`, {
    method: 'POST',
    body: { body },
  })
}

export function postIncidentPenalty(
  incidentId: string,
  input: { amount: number; reason: string },
): Promise<PenaltyResponse> {
  // PenaltyIn requires confirm:true; the console always sends the explicit
  // operator confirmation that arms this call.
  return api<PenaltyResponse>(`/v1/admin/incidents/${incidentId}/penalty`, {
    method: 'POST',
    body: { amount: input.amount, reason: input.reason, confirm: true },
  })
}

/* ---------- page ---------- */

export default function AdminMalpractice() {
  const { user } = useAuth()
  // Event context (F2): the selection is owned by the shell's
  // SelectedEventProvider (persisted per browser, resolved to the persisted
  // id, then the live event, then the newest), so this page, the AdminShell
  // header chip and the other admin pages all follow one event instead of
  // each resolving a private default from its own events query.
  const { events, eventId, setEventId, isLoading: eventsLoading, isError: eventsError } = useSelectedEvent()
  const [tab, setTab] = useState<'incidents' | 'audit'>('incidents')

  return (
    <div className="stack-lg">
      <div className="admin-page-head">
        <div>
          <span className="exhibit-num">INTEGRITY</span>
          <h1 className="display admin-page-title">Malpractice and incidents</h1>
          <p className="muted small" style={{ marginTop: 6, maxWidth: '72ch' }}>
            Detections are alerts requiring human review, not proof of cheating. Review the event trail, record notes,
            issue warnings and apply audited penalties. Every action writes a server audit entry.
          </p>
        </div>
      </div>

      <div className="field" style={{ width: 360, maxWidth: '100%' }}>
        <label className="field-label" htmlFor="malpractice-event">Event</label>
        <div className="select-wrap">
          <select id="malpractice-event" className="select" value={eventId} onChange={(e) => setEventId(e.target.value)}>
            <option value="">Select event</option>
            {events.map((e) => (
              <option key={e.id} value={e.id}>{e.name} ({e.status})</option>
            ))}
          </select>
        </div>
      </div>
      {eventsLoading && <LoadingShell label="Loading events" />}
      {!eventsLoading && !eventsError && events.length === 0 && (
        <EmptyState title="No events yet" note="Create an event under live operations before reviewing incidents." />
      )}

      <div className="tabs" role="tablist">
        <button role="tab" aria-selected={tab === 'incidents'} className={`tab ${tab === 'incidents' ? 'active' : ''}`} onClick={() => setTab('incidents')}>Incidents</button>
        <button role="tab" aria-selected={tab === 'audit'} className={`tab ${tab === 'audit' ? 'active' : ''}`} onClick={() => setTab('audit')}>Related audit trail</button>
      </div>

      {tab === 'incidents' && eventId && <IncidentsSection eventId={eventId} role={user?.role ?? null} />}
      {tab === 'audit' && <IncidentAuditSection />}
    </div>
  )
}

/* ---------- incidents list ---------- */

export function IncidentsSection({ eventId, role }: { eventId: string; role: Role | null }) {
  const canView = role === 'organizer' || role === 'admin'
  const [typeFilter, setTypeFilter] = useState('')
  const [statusFilter, setStatusFilter] = useState('')
  const [sevFilter, setSevFilter] = useState('')
  const [teamFilter, setTeamFilter] = useState('')
  const [openId, setOpenId] = useState<string | null>(null)

  // require_organizer on every incident route: the section stays fail-closed
  // until the session role is known and authorized, and no request leaves the
  // browser for other roles.
  const typesQ = useQuery({
    queryKey: ['admin-malpractice-types'],
    queryFn: () => api<MalpracticeEventTypesResponse>('/v1/admin/malpractice/event-types'),
    staleTime: 60_000,
    enabled: canView,
  })
  const teamsQ = useQuery({
    queryKey: ['admin-teams', eventId],
    queryFn: () => api<{ teams: AdminTeam[] }>(`/v1/admin/events/${eventId}/teams`),
    enabled: canView,
  })
  // R4-M4: offset-paginated incidents (the backend accepts limit 1..100 and
  // answers { incidents, total, limit, offset }). Pages accumulate like the
  // disputes panel on the operations page; changing a filter builds a new
  // key, which resets the accumulation. The first-page URL stays
  // ?limit=50; offset is appended only from the second page on.
  const incidentsQ = useInfiniteQuery({
    queryKey: ['admin-incidents', eventId, typeFilter, statusFilter, sevFilter, teamFilter],
    queryFn: ({ pageParam }) => {
      const params = new URLSearchParams()
      if (typeFilter) params.set('type', typeFilter)
      if (statusFilter) params.set('status', statusFilter)
      if (sevFilter) params.set('severity', sevFilter)
      if (teamFilter) params.set('team_id', teamFilter)
      params.set('limit', String(PAGE_SIZES.incidents))
      if (pageParam > 0) params.set('offset', String(pageParam))
      const qs = params.toString()
      return api<IncidentsResponse>(`/v1/admin/events/${eventId}/incidents${qs ? `?${qs}` : ''}`)
    },
    initialPageParam: 0,
    getNextPageParam: (lastPage) =>
      lastPage.offset + lastPage.incidents.length < lastPage.total
        ? lastPage.offset + lastPage.incidents.length
        : undefined,
    refetchInterval: 15_000,
    enabled: canView,
  })

  if (!canView) return null

  const incidents = incidentsQ.data?.pages.flatMap((page) => page.incidents) ?? []
  const total = incidentsQ.data?.pages[0]?.total ?? 0
  const typeLabel = (value: string) => typesQ.data?.types.find((t) => t.value === value)?.label ?? value

  return (
    <Panel
      title="Incidents"
      actions={<Chip tone="muted">{`auto-refresh ${LIVE_POLL_MS / 1000}s`}</Chip>}
    >
      <div className="admin-toolbar">
        <div className="select-wrap">
          <select className="select" aria-label="Filter by type" value={typeFilter} onChange={(e) => setTypeFilter(e.target.value)}>
            <option value="">All event types</option>
            {(typesQ.data?.types ?? []).map((t) => <option key={t.value} value={t.value}>{t.label}</option>)}
          </select>
        </div>
        <div className="select-wrap">
          <select className="select" aria-label="Filter by status" value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}>
            <option value="">All statuses</option>
            {STATUSES.map((s) => <option key={s} value={s}>{statusLabel(s)}</option>)}
          </select>
        </div>
        <div className="select-wrap">
          <select className="select" aria-label="Filter by severity" value={sevFilter} onChange={(e) => setSevFilter(e.target.value)}>
            <option value="">All severities</option>
            {SEVERITIES.map((s) => <option key={s} value={s}>{s}</option>)}
          </select>
        </div>
        <div className="select-wrap">
          <select className="select" aria-label="Filter by team" value={teamFilter} onChange={(e) => setTeamFilter(e.target.value)}>
            <option value="">All teams</option>
            {(teamsQ.data?.teams ?? []).map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
          </select>
        </div>
      </div>

      {typesQ.isLoading && <LoadingShell label="Loading incident types" />}
      {incidentsQ.isLoading && <LoadingShell label="Loading incidents" />}
      {incidentsQ.isError && <ErrorBanner error={incidentsQ.error} onRetry={() => void incidentsQ.refetch()} />}
      {incidentsQ.data && incidents.length === 0 && (
        <EmptyState title="No incidents" note="No incident matches these filters for this event." />
      )}
      {incidents.length > 0 && (
        <div className="table-scroll">
          <table className="table">
            <caption className="sr-only">Malpractice incidents</caption>
            <thead>
              <tr>
                <th scope="col">Team</th>
                <th scope="col">Participant</th>
                <th scope="col">Event</th>
                <th scope="col">Timestamp</th>
                <th scope="col">Stage</th>
                <th scope="col">Severity</th>
                <th scope="col">Status</th>
                <th scope="col">Flags</th>
                <th scope="col">Actions</th>
              </tr>
            </thead>
            <tbody>
              {incidents.map((i) => (
                <tr key={i.id}>
                  <td className="small">{i.teamName}</td>
                  <td className="small">{i.participantName ?? '-'}</td>
                  <td className="small">{typeLabel(i.type)}</td>
                  <td className="mono small">{fmtDateTime(i.timestamp)}</td>
                  <td className="small">{i.roundName ?? '-'}</td>
                  <td><Chip tone={sevTone(i.severity)}>{i.severity}</Chip></td>
                  <td><StatusChip value={i.status} /></td>
                  <td className="small">
                    {i.warningIssued && <Chip tone="warn">warned</Chip>}{' '}
                    {i.penaltyApplied && <Chip tone="danger">penalized</Chip>}
                    {!i.warningIssued && !i.penaltyApplied && <span className="muted small">-</span>}
                  </td>
                  <td><Button size="sm" onClick={() => setOpenId(i.id)}>Open</Button></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {incidents.length > 0 && (
        <div style={{ display: 'flex', gap: 10, alignItems: 'center', marginTop: 10, flexWrap: 'wrap' }}>
          <span className="muted small">
            Showing {incidents.length} of {total} for the current filters. The server enforces the status machine
            (new to under review to confirmed or dismissed to action taken).
          </span>
          {/* R4-M4: offset-based Load more; disabled while the next page is
              in flight, hidden once every row is loaded. */}
          {incidentsQ.hasNextPage && (
            <Button size="sm" disabled={incidentsQ.isFetchingNextPage} onClick={() => void incidentsQ.fetchNextPage()}>
              {incidentsQ.isFetchingNextPage ? 'Loading' : 'Load more'}
            </Button>
          )}
          {!incidentsQ.hasNextPage && incidentsQ.data && <span className="muted small">All {total} loaded</span>}
        </div>
      )}

      {openId && <IncidentDetailModal incidentId={openId} role={role} onClose={() => setOpenId(null)} />}
    </Panel>
  )
}

/* ---------- incident detail ---------- */

export function IncidentDetailModal({
  incidentId,
  role,
  onClose,
}: {
  incidentId: string
  role: Role | null
  onClose: () => void
}) {
  const queryClient = useQueryClient()
  const isAdmin = role === 'admin'
  const [note, setNote] = useState('')
  const [warningBody, setWarningBody] = useState('')
  const [penaltyAmount, setPenaltyAmount] = useState('5')
  const [penaltyReason, setPenaltyReason] = useState('')
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [severityChoice, setSeverityChoice] = useState<IncidentSeverity | ''>('')
  const [stepUpUntil, setStepUpUntil] = useState<number | null>(null)
  const { nowMs, elevated } = useStepUpWindow(stepUpUntil)

  const q = useQuery({
    queryKey: ['admin-incident', incidentId],
    queryFn: () => api<IncidentDetail>(`/v1/admin/incidents/${incidentId}`),
  })

  function showError(err: unknown) {
    if (needsStepUp(err)) setStepUpUntil(null)
    setError(err instanceof ApiRequestError ? adminErrorText(err) : 'The operation failed.')
  }

  async function refresh() {
    await queryClient.invalidateQueries({ queryKey: ['admin-incident', incidentId] })
    await queryClient.invalidateQueries({ queryKey: ['admin-incidents'] })
  }

  async function transition(next: IncidentStatus) {
    setBusy(`status-${next}`)
    setError(null)
    setNotice(null)
    try {
      await setIncidentStatus(incidentId, next, severityChoice || undefined)
      setNotice(`Status set to ${statusLabel(next)}.`)
      setSeverityChoice('')
      await refresh()
    } catch (err) {
      showError(err)
    } finally {
      setBusy(null)
    }
  }

  async function updateSeverity() {
    if (!severityChoice || !q.data) return
    setBusy('severity')
    setError(null)
    setNotice(null)
    try {
      // The contract only carries severity alongside a status write; the
      // backend accepts a same-status PATCH, which is what a pure severity
      // change uses. The server keeps enforcing the vocabulary.
      // Q10 (intentional, no product change): no confirmation dialog before a
      // severity edit; the write is audited with actor and previous state and
      // is reversible through this same control.
      await setIncidentStatus(incidentId, q.data.status, severityChoice)
      setNotice(`Severity set to ${severityChoice}.`)
      setSeverityChoice('')
      await refresh()
    } catch (err) {
      showError(err)
    } finally {
      setBusy(null)
    }
  }

  async function addNote() {
    setBusy('note')
    setError(null)
    setNotice(null)
    try {
      await postIncidentNote(incidentId, note.trim())
      setNote('')
      setNotice('Investigation note recorded.')
      await refresh()
    } catch (err) {
      showError(err)
    } finally {
      setBusy(null)
    }
  }

  async function warn() {
    setBusy('warning')
    setError(null)
    setNotice(null)
    try {
      await postIncidentWarning(incidentId, warningBody.trim())
      setWarningBody('')
      setNotice('Warning issued to the team and recorded on the incident.')
      await refresh()
    } catch (err) {
      showError(err)
    } finally {
      setBusy(null)
    }
  }

  async function applyPenalty() {
    const amount = Number(penaltyAmount)
    setBusy('penalty')
    setError(null)
    setNotice(null)
    try {
      const res = await postIncidentPenalty(incidentId, { amount, reason: penaltyReason.trim() })
      setPenaltyReason('')
      setPenaltyAmount('5')
      // PDF-NIT-15: the ledger entry is negative, so phrase the magnitude with
      // its direction instead of printing "-5 points applied".
      setNotice(
        `Penalty of ${Math.abs(res.penalty_points)} points deducted; the incident moved to ${statusLabel(res.status)}.` +
          (res.snapshot_refresh_queued ? ' A public leaderboard snapshot refresh was queued.' : ''),
      )
      await refresh()
    } catch (err) {
      showError(err)
    } finally {
      setBusy(null)
    }
  }

  // PenaltyIn (backend): amount > 0, le 99999999.99, two decimals (MAJ-6);
  // the 0.01 floor already excludes zero.
  const amountOk = pointsInputValid(penaltyAmount, { min: 0.01, max: PENALTY_MAX })
  const reasonOk = penaltyReason.trim().length >= 1 && penaltyReason.trim().length <= 2000
  const incident = q.data

  return (
    <Modal title="Incident review" onClose={onClose} wide actions={<Button onClick={onClose}>Close</Button>}>
      {q.isLoading && <LoadingShell label="Loading incident" />}
      {q.isError && <ErrorBanner error={q.error} onRetry={() => void q.refetch()} />}
      {error && <div className="banner banner-tone-danger" role="alert">{error}</div>}
      {notice && <div className="banner banner-tone-ok" role="status">{notice}</div>}
      {incident && (
        <div className="stack" style={{ gap: 14 }}>
          <div className="kv-grid" style={{ marginBottom: 0 }}>
            <div className="panel-2" style={{ padding: 10 }}>
              <span className="overline">Team</span>
              <div className="small">{incident.teamName}</div>
            </div>
            <div className="panel-2" style={{ padding: 10 }}>
              <span className="overline">Participant</span>
              <div className="small">{incident.participantName ?? '-'}</div>
            </div>
            <div className="panel-2" style={{ padding: 10 }}>
              <span className="overline">Event type</span>
              <div className="small">{incident.type}</div>
            </div>
            <div className="panel-2" style={{ padding: 10 }}>
              <span className="overline">Timestamp</span>
              <div className="small mono">{fmtDateTime(incident.timestamp)}</div>
            </div>
            <div className="panel-2" style={{ padding: 10 }}>
              <span className="overline">Stage</span>
              <div className="small">{incident.roundName ?? 'no stage attached'}</div>
            </div>
            <div className="panel-2" style={{ padding: 10 }}>
              <span className="overline">Status</span>
              <div className="small" style={{ display: 'inline-flex', gap: 6, alignItems: 'center' }}>
                <StatusChip value={incident.status} />
                {incident.warningIssued && <Chip tone="warn">warned</Chip>}
                {incident.penaltyApplied && <Chip tone="danger">penalized</Chip>}
              </div>
            </div>
          </div>

          <div>
            <span className="overline" style={{ display: 'block', marginBottom: 6 }}>Status transitions</span>
            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
              {(STATUS_TRANSITIONS[incident.status] ?? []).length === 0 && (
                <span className="muted small">Terminal status; no further transitions.</span>
              )}
              {(STATUS_TRANSITIONS[incident.status] ?? []).map((s) => (
                <Button key={s} size="sm" disabled={busy !== null} onClick={() => void transition(s)}>
                  {statusLabel(s)}
                </Button>
              ))}
              {/* PDF-NIT-21: div wrapper - a span illegally nested the
                  block-level .select-wrap div inside an inline element. */}
              <div style={{ display: 'inline-flex', gap: 6, alignItems: 'center' }}>
                <div className="select-wrap">
                  <select
                    className="select"
                    aria-label="Set severity"
                    value={severityChoice}
                    onChange={(e) => setSeverityChoice(e.target.value as IncidentSeverity | '')}
                  >
                    <option value="">Severity</option>
                    {SEVERITIES.map((s) => <option key={s} value={s}>{s}</option>)}
                  </select>
                </div>
                <Button size="sm" disabled={busy !== null || !severityChoice} onClick={() => void updateSeverity()}>
                  Update severity
                </Button>
              </div>
            </div>
            <p className="muted small" style={{ marginTop: 6, marginBottom: 0 }}>
              The server records the actor and the previous state on every transition.
            </p>
          </div>

          <div>
            <span className="overline" style={{ display: 'block', marginBottom: 6 }}>Event history</span>
            <div className="ruled" style={{ maxHeight: 200, overflowY: 'auto' }}>
              {incident.events.length === 0 && <p className="muted small" style={{ padding: '8px 0' }}>No events yet.</p>}
              {incident.events.map((e) => (
                <div key={e.id} className="kv-row">
                  <span className="mono small muted">{fmtDateTime(e.timestamp)}</span>
                  <span className="small"><span className="mono" style={{ color: 'var(--signal)' }}>{e.kind}</span> {e.detail}</span>
                </div>
              ))}
            </div>
          </div>

          <div>
            <span className="overline" style={{ display: 'block', marginBottom: 6 }}>Notes</span>
            <div className="ruled" style={{ maxHeight: 160, overflowY: 'auto' }}>
              {incident.notes.length === 0 && <p className="muted small" style={{ padding: '8px 0' }}>No notes.</p>}
              {incident.notes.map((n) => (
                <div key={n.id} className="kv-row">
                  <span className="mono small muted">{fmtDateTime(n.timestamp)} {'·'} {n.admin}</span>
                  <span className="small">{n.body}</span>
                </div>
              ))}
            </div>
            <div style={{ display: 'flex', gap: 8, marginTop: 8, flexWrap: 'wrap' }}>
              <input
                className="input"
                style={{ flex: '1 1 200px' }}
                placeholder="Add an investigation note"
                aria-label="Add note"
                maxLength={2000}
                value={note}
                onChange={(e) => setNote(e.target.value)}
              />
              <Button size="sm" disabled={busy !== null || !note.trim()} onClick={() => void addNote()}>Add note</Button>
            </div>
          </div>

          <div className="panel-2" style={{ padding: 12 }}>
            <span className="overline" style={{ display: 'block', marginBottom: 6 }}>Issue warning</span>
            <p className="muted small" style={{ marginTop: 0 }}>
              Delivers the message to the participant and marks the incident as warned. The warning text is recorded
              with your identity.
            </p>
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              <input
                className="input"
                style={{ flex: '1 1 240px' }}
                placeholder="Warning text sent to the team"
                aria-label="Warning text"
                maxLength={2000}
                value={warningBody}
                onChange={(e) => setWarningBody(e.target.value)}
              />
              <ConfirmButton
                label="Issue warning"
                confirmLabel="Confirm warning"
                variant="primary"
                disabled={busy !== null || !warningBody.trim()}
                onConfirm={() => void warn()}
              />
            </div>
          </div>

          <div className="panel-2" style={{ padding: 12 }}>
            <span className="overline" style={{ display: 'flex', gap: 8, alignItems: 'center', marginBottom: 6 }}>
              Apply penalty <StepUpGateHint />
            </span>
            {!isAdmin ? (
              <p className="muted small" style={{ marginTop: 0 }}>
                Only administrators can apply a malpractice penalty. Organizers record notes, warnings and status
                changes; an admin appends the ledger entry.
              </p>
            ) : (
              <>
                <StepUpPanel
                  stepUpUntil={stepUpUntil}
                  onStepUp={setStepUpUntil}
                  nowMs={nowMs}
                  note="Malpractice penalties append an immutable ledger entry and require a fresh password confirmation."
                />
                <p className="muted small" style={{ marginTop: 0 }}>
                  Requires status confirmed and an attached stage. The penalty is a negative append-only ledger entry
                  (reason code MALPRACTICE) and moves the incident to action taken.
                </p>
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 10 }}>
                  <Field label="Penalty amount" htmlFor="pen-amt" required hint="Positive value, two decimals.">
                    <input
                      id="pen-amt"
                      className="input mono-input"
                      type="number"
                      min={0.01}
                      step={0.01}
                      value={penaltyAmount}
                      onChange={(e) => setPenaltyAmount(e.target.value)}
                    />
                  </Field>
                  <Field label="Reason" htmlFor="pen-reason" required hint="Recorded permanently in the audit trail.">
                    <textarea
                      id="pen-reason"
                      className="textarea"
                      maxLength={2000}
                      value={penaltyReason}
                      onChange={(e) => setPenaltyReason(e.target.value)}
                    />
                  </Field>
                </div>
                <ConfirmButton
                  label={busy === 'penalty' ? 'Working' : 'Apply penalty'}
                  confirmLabel="Apply penalty"
                  variant="danger"
                  disabled={
                    busy !== null ||
                    !elevated ||
                    !amountOk ||
                    !reasonOk ||
                    incident.status !== 'confirmed' ||
                    incident.penaltyApplied ||
                    !incident.roundId
                  }
                  onConfirm={() => void applyPenalty()}
                  title={
                    !elevated
                      ? 'Requires identity confirmation above'
                      : incident.status !== 'confirmed'
                        ? 'The incident must be confirmed before a penalty can be applied'
                        : incident.penaltyApplied
                          ? 'A penalty was already applied to this incident'
                          : !incident.roundId
                            ? 'The incident has no attached stage'
                            : 'Appends a negative ledger entry and moves the incident to action taken'
                  }
                />
              </>
            )}
          </div>
        </div>
      )}
    </Modal>
  )
}

/* ---------- related audit trail ---------- */

/** Actions that belong to the incident and scoring workflows (audit action names). */
const RELATED_ACTION_PREFIXES = ['incident.', 'malpractice.', 'scoring.']

export function IncidentAuditSection() {
  const [scope, setScope] = useState<'related' | 'all'>('related')
  // Ask the server for each related action family independently. Filtering a
  // single mixed 100-row window can hide older incident/scoring activity when
  // high-volume telemetry occupies the newest rows.
  const q = useQuery({
    queryKey: ['admin-audit', PAGE_SIZES.audit, scope],
    queryFn: async () => {
      type AuditEntry = { seq: number; ts: string; actor_role: string; action: string; entity_type: string; entity_id: string }
      type AuditPage = { entries: AuditEntry[]; total: number; next_cursor?: string | null }
      const fetchPage = (prefix?: string) => api<AuditPage>(
        `/v1/admin/audit?limit=${PAGE_SIZES.audit}${prefix ? `&action_prefix=${encodeURIComponent(prefix)}` : ''}`,
      )

      if (scope === 'all') return fetchPage()
      const pages = await Promise.all(RELATED_ACTION_PREFIXES.map((prefix) => fetchPage(prefix)))
      return {
        entries: pages.flatMap((page) => page.entries).sort((a, b) => b.seq - a.seq),
        total: pages.reduce((sum, page) => sum + page.total, 0),
        next_cursor: null,
      }
    },
    refetchInterval: 15_000,
  })

  const entries = q.data?.entries ?? []

  return (
    <Panel
      title="Related audit trail"
      actions={
        <div className="select-wrap">
          <select className="select" aria-label="Audit scope" value={scope} onChange={(e) => setScope(e.target.value as 'related' | 'all')}>
            <option value="related">Incident and scoring actions</option>
            <option value="all">All actions</option>
          </select>
        </div>
      }
    >
      <p className="muted small" style={{ marginTop: 0 }}>
        Related mode loads up to 100 newest entries for each server-side action prefix (incident., malpractice.,
        scoring.) and merges them by sequence. The full log with chain verification lives under live operations.
      </p>
      {q.isLoading && <LoadingShell label="Loading audit trail" />}
      {q.isError && <ErrorBanner error={q.error} onRetry={() => void q.refetch()} />}
      {q.data && entries.length === 0 && (
        <EmptyState title="No related entries" note="Incident and scoring actions will appear here as they happen." />
      )}
      {entries.length > 0 && (
        <div className="table-scroll" style={{ maxHeight: 420, overflowY: 'auto' }}>
          <table className="table">
            <caption className="sr-only">Incident and scoring audit entries</caption>
            <thead>
              <tr>
                <th scope="col">Seq</th>
                <th scope="col">Time</th>
                <th scope="col">Actor</th>
                <th scope="col">Action</th>
                <th scope="col">Entity</th>
              </tr>
            </thead>
            <tbody>
              {entries.map((e) => (
                <tr key={e.seq}>
                  <td className="mono small">{e.seq}</td>
                  <td className="mono small">{fmtDateTime(e.ts)}</td>
                  <td className="mono small">{e.actor_role}</td>
                  <td className="mono small" style={{ color: 'var(--signal)' }}>{e.action}</td>
                  <td className="mono small" style={{ maxWidth: 220, wordBreak: 'break-all' }}>{e.entity_type}:{e.entity_id.slice(0, 13)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <p className="muted small" style={{ marginTop: 10 }}>
        Showing {entries.length} of {q.data?.total ?? 0} matching tenant entries
        {scope === 'related' ? '(up to 100 per action prefix)' : '(latest 100 tenant entries)'}.
      </p>
    </Panel>
  )
}
