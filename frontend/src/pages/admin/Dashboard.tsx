import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useInfiniteQuery, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, ApiRequestError } from '../../lib/api'
import { useAuth } from '../../lib/auth'
import type {
  AdminEvent,
  AdminProgressResponse,
  AdminProgressTeam,
  AuditEntry,
  AuditVerifyResult,
  ChallengeVersionRow,
  Dispute,
  ExportFile,
  FeatureFlag,
  LiveStage,
  ReadinessItem,
  Role,
  SystemHealth,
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
  KVRow,
} from '../../ui/components'
import {
  adminErrorText,
  downloadCsv,
  needsStepUp,
  StepUpGateHint,
  StepUpPanel,
  useStepUpWindow,
} from '../../components/StepUp'
import { PAGE_SIZES, pointsInputValid, nextAuditLimit, refreshEventsAfterCreate } from '../../admin/helpers'
import { useAdminLive } from '../../admin/useAdminLive'
import { useSelectedEvent } from '../../admin/SelectedEvent'

/* event lifecycle transitions as implemented by the backend */
const EVENT_TRANSITIONS: Record<string, string[]> = {
  draft: ['configured'],
  configured: ['ready', 'draft'],
  ready: ['live'],
  live: ['closed'],
  closed: ['finalized'],
  finalized: ['archived'],
}

/* stage control actions per current status (backend mapping) */
const STAGE_ACTIONS: Record<string, string[]> = {
  draft: ['seal'],
  sealed: ['arm'],
  armed: ['start'],
  active: ['pause', 'end'],
  paused: ['resume', 'end'],
  ended: [],
  evaluating: [],
  released: [],
  final: [],
}
const ACTION_LABELS: Record<string, string> = {
  seal: 'Seal',
  arm: 'Arm',
  start: 'Start',
  pause: 'Pause',
  resume: 'Resume',
  end: 'End',
  extend: 'Extend',
}

/* ---------------- events + lifecycle ---------------- */

function EventsSection({
  selectedId,
  onCreated,
}: {
  selectedId: string | null
  /** Called with the created event id so the page can select it (R4-M2). */
  onCreated: (eventId: string) => void
}) {
  const queryClient = useQueryClient()
  // Event context (F2): the provider owns the events list query, so this
  // section's lifecycle table and the shell header chip always describe the
  // same event set. The invalidations below still refresh the shared cache.
  const { events, isLoading: eventsLoading, isError: eventsError } = useSelectedEvent()
  const [error, setError] = useState<string | null>(null)
  const [busyId, setBusyId] = useState<string | null>(null)
  const [creating, setCreating] = useState(false)
  const [showCreate, setShowCreate] = useState(false)
  const [form, setForm] = useState({ name: '', slug: '', duration: '180', maxP: '50', maxT: '12' })
  // Review fix (wave 4, cycle 2): the backend requires a documented reason
  // (REM-005, 3..500) plus step-up for every lifecycle transition; the console
  // previously sent neither, so every transition 422/403ed.
  const [reason, setReason] = useState('')
  const [stepUpUntil, setStepUpUntil] = useState<number | null>(null)
  const { nowMs, elevated } = useStepUpWindow(stepUpUntil)

  async function transition(ev: AdminEvent, target: string) {
    if (!elevated) {
      setError('Confirm your password in the step-up panel before changing the event lifecycle.')
      return
    }
    if (reason.trim().length < 3) {
      setError('A transition reason of at least 3 characters is required.')
      return
    }
    setBusyId(ev.id)
    setError(null)
    try {
      await api<{ ok: boolean }>(`/v1/admin/events/${ev.id}/status`, {
        method: 'POST',
        body: { status: target, reason: reason.trim() },
      })
      await queryClient.invalidateQueries({ queryKey: ['admin-events'] })
    } catch (err) {
      if (needsStepUp(err)) setStepUpUntil(null)
      setError(adminErrorText(err))
    } finally {
      setBusyId(null)
    }
  }

  async function createEvent(e: React.FormEvent) {
    e.preventDefault()
    // R4-M5: busy guard; a double click on Create event used to POST twice.
    if (creating) return
    setCreating(true)
    setError(null)
    try {
      const created = await api<{ event_id: string }>('/v1/admin/events', {
        method: 'POST',
        body: {
          name: form.name.trim(),
          slug: form.slug.trim(),
          duration_minutes: Number(form.duration) || 180,
          max_participants: Number(form.maxP) || 50,
          max_teams: Number(form.maxT) || 12,
        },
      })
      setForm({ name: '', slug: '', duration: '180', maxP: '50', maxT: '12' })
      setShowCreate(false)
      // Select the event that was just created so the operator does not have
      // to hunt for it in the picker (R4-M2).
      // A pending pre-create list request can otherwise be reused by
      // invalidateQueries. Cancel it first so the next result is post-create.
      await refreshEventsAfterCreate(
        () => queryClient.cancelQueries({ queryKey: ['admin-events'] }),
        onCreated,
        () => queryClient.invalidateQueries({ queryKey: ['admin-events'] }),
        created.event_id,
      )
    } catch (err) {
      setError(adminErrorText(err))
    } finally {
      setCreating(false)
    }
  }

  return (
    <Panel
      exhibit="EX-01"
      title="Events and lifecycle"
      actions={
        <Button size="sm" disabled={eventsError} onClick={() => setShowCreate((s) => !s)}>
          {showCreate ? 'Close form' : 'New event'}
        </Button>
      }
    >
      {error && <ErrorBanner error={new ApiRequestError({ code: 'OPERATION', serverMessage: error })} />}
      {events.length > 0 && (
        <div className="stack" style={{ gap: 10, marginBottom: 10 }}>
          <StepUpPanel
            stepUpUntil={stepUpUntil}
            onStepUp={setStepUpUntil}
            nowMs={nowMs}
            note="Lifecycle transitions require identity confirmation and a documented reason."
          />
          <div className="stack" style={{ gap: 6 }}>
            <label className="overline" htmlFor="event-transition-reason">Transition reason (required, 3..500)</label>
            <input
              id="event-transition-reason"
              className="input"
              value={reason}
              maxLength={500}
              placeholder="Why is this transition happening? Recorded in the audit log."
              onChange={(e) => setReason(e.target.value)}
            />
          </div>
        </div>
      )}
      {eventsLoading && <LoadingShell label="Loading events" />}
      {!eventsLoading && !eventsError && events.length === 0 && (
        <EmptyState title="No events yet" note="Create the event record first; stages and teams attach to it." />
      )}
      {events.length > 0 && (
        <div className="table-scroll">
          <table className="table">
            <caption className="sr-only">Events with lifecycle controls</caption>
            <thead>
              <tr>
                <th scope="col">Event</th>
                <th scope="col">Status</th>
                <th scope="col">Start</th>
                <th scope="col">Caps</th>
                <th scope="col">Versions</th>
                <th scope="col">Transitions</th>
              </tr>
            </thead>
            <tbody>
              {events.map((ev) => (
                <tr key={ev.id} style={ev.id === selectedId ? { background: 'var(--panel-2)' } : undefined}>
                  <td>
                    <div style={{ fontWeight: 600 }}>{ev.name}</div>
                    <div className="muted small mono">{ev.slug}</div>
                  </td>
                  <td><StatusChip value={ev.status} /></td>
                  <td className="mono small">{ev.starts_at ? fmtDateTime(ev.starts_at) : 'not set'}</td>
                  <td className="mono small">{ev.max_participants}p / {ev.max_teams}t</td>
                  <td className="mono small">rules v{ev.rules_version} {'·'} config v{ev.config_version}</td>
                  <td>
                    <span style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
                      {(EVENT_TRANSITIONS[ev.status] ?? []).map((t) => (
                        <ConfirmButton
                          key={t}
                          label={`To ${t}`}
                          confirmLabel={`Set ${t}`}
                          disabled={busyId === ev.id || reason.trim().length < 3 || !elevated}
                          onConfirm={() => void transition(ev, t)}
                        />
                      ))}
                      {(EVENT_TRANSITIONS[ev.status] ?? []).length === 0 && <span className="muted small">terminal</span>}
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {showCreate && (
        <form onSubmit={createEvent} className="stack panel-2" style={{ gap: 12, padding: 14, marginTop: 14 }} aria-label="Create event">
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: 12 }}>
            <Field label="Name" htmlFor="ev-name" required>
              <input id="ev-name" className="input" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} required minLength={3} />
            </Field>
            <Field label="Slug (lowercase, dashes)" htmlFor="ev-slug" required>
              <input id="ev-slug" className="input mono-input" value={form.slug} onChange={(e) => setForm({ ...form, slug: e.target.value })} required pattern="[a-z0-9-]+" minLength={3} />
            </Field>
            <Field label="Duration (min)" htmlFor="ev-dur">
              <input id="ev-dur" className="input mono-input" type="number" min={30} max={480} value={form.duration} onChange={(e) => setForm({ ...form, duration: e.target.value })} />
            </Field>
            <Field label="Max participants" htmlFor="ev-mp">
              <input id="ev-mp" className="input mono-input" type="number" min={1} value={form.maxP} onChange={(e) => setForm({ ...form, maxP: e.target.value })} />
            </Field>
            <Field label="Max teams" htmlFor="ev-mt">
              <input id="ev-mt" className="input mono-input" type="number" min={1} value={form.maxT} onChange={(e) => setForm({ ...form, maxT: e.target.value })} />
            </Field>
          </div>
          <div>
            <Button type="submit" variant="primary" disabled={creating}>{creating ? 'Creating' : 'Create event'}</Button>
            <span className="muted small" style={{ marginLeft: 10 }}>
              Timezone defaults to Asia/Kolkata. Stages are created under the live ops panel after the event exists.
            </span>
          </div>
        </form>
      )}
    </Panel>
  )
}

/* ---------------- live ops + stages ---------------- */

/* Release is offered for ended/evaluating stages, for released/final
   stages whose publication marker is still missing (the legacy retry path
   the backend accepts), and for published released/final stages, where a
   re-click is the documented event-day recovery: the backend re-arms the
   public snapshot refresh when the publication transaction committed but
   its snapshot job died (participants stuck on "No results published yet").
   The API remains the enforcement point. */
function releasable(st: LiveStage): boolean {
  if (st.status === 'ended' || st.status === 'evaluating') return true
  return st.status === 'released' || st.status === 'final'
}

function LiveOpsSection({ eventId }: { eventId: string }) {
  const queryClient = useQueryClient()
  const q = useAdminLive(eventId, 5_000)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [reasons, setReasons] = useState<Record<string, string>>({})
  const [extendSeconds, setExtendSeconds] = useState<Record<string, string>>({})
  const [announce, setAnnounce] = useState({ severity: 'info', audience: 'all', body: '' })
  const [announceDone, setAnnounceDone] = useState<string | null>(null)
  const [releaseNotice, setReleaseNotice] = useState<string | null>(null)
  const [stepUpUntil, setStepUpUntil] = useState<number | null>(null)
  const { nowMs, elevated } = useStepUpWindow(stepUpUntil)

  async function stageAction(stageId: string, action: string) {
    // PDF-MIN-12: stage control is step_up_verified server-side
    // (POST /v1/admin/stages/{id}/control), so mirror the release() gate
    // here instead of letting every click 403.
    if (!elevated) {
      setError('Confirm your password in the step-up panel before driving a stage.')
      return
    }
    setBusy(true)
    setError(null)
    try {
      await api<{ ok: boolean }>(`/v1/admin/stages/${stageId}/control`, {
        method: 'POST',
        body: { action, reason: reasons[stageId] ?? '' },
      })
      await queryClient.invalidateQueries({ queryKey: ['admin-live', eventId] })
    } catch (err) {
      if (needsStepUp(err)) setStepUpUntil(null)
      setError(adminErrorText(err))
    } finally {
      setBusy(false)
    }
  }

  async function extendStage(stageId: string) {
    if (!elevated) {
      setError('Confirm your password in the step-up panel before driving a stage.')
      return
    }
    // PDF-NIT-14: parse the seconds and require a number the backend accepts
    // (extend takes 1..3600 s per call); the string '0' used to pass the old
    // truthiness check and 422 server-side.
    const seconds = Number(extendSeconds[stageId] ?? '')
    if (!Number.isFinite(seconds) || seconds < 1 || seconds > 3600) return
    setBusy(true)
    setError(null)
    try {
      await api<{ ok: boolean }>(`/v1/admin/stages/${stageId}/control`, {
        method: 'POST',
        body: { action: 'extend', seconds, reason: reasons[stageId] ?? '' },
      })
      await queryClient.invalidateQueries({ queryKey: ['admin-live', eventId] })
    } catch (err) {
      if (needsStepUp(err)) setStepUpUntil(null)
      setError(adminErrorText(err))
    } finally {
      setBusy(false)
    }
  }

  async function release(stageId: string, action: 'evaluate' | 'release') {
    if (!elevated) {
      setError('Confirm your password in the step-up panel before evaluating or publishing results.')
      return
    }
    setBusy(true)
    setError(null)
    setReleaseNotice(null)
    try {
      const res = await api<{
        ok: boolean
        already_published?: boolean
        snapshot_refresh_queued?: boolean
      }>(`/v1/admin/stages/${stageId}/release`, {
        method: 'POST',
        body: { action, reason: reasons[stageId] || 'results release' },
      })
      // Event-day recovery path (m7): the backend re-armed the public
      // snapshot refresh after the original publication's snapshot job died.
      if (res.snapshot_refresh_queued) {
        setReleaseNotice('Publication snapshot was stale - public refresh re-queued. Participants should see results within seconds.')
      } else if (res.already_published && action === 'release') {
        setReleaseNotice('Results were already published and the public snapshot is fresh - no action taken.')
      }
      await queryClient.invalidateQueries({ queryKey: ['admin-live', eventId] })
    } catch (err) {
      if (needsStepUp(err)) setStepUpUntil(null)
      setError(adminErrorText(err))
    } finally {
      setBusy(false)
    }
  }

  async function postAnnouncement(e: React.FormEvent) {
    e.preventDefault()
    setBusy(true)
    setError(null)
    setAnnounceDone(null)
    try {
      // AUD-008 landed: the write path persists `audience`
      // (all|participants|staff); the read side filters per role, so
      // participants/staff notices reach only their audience.
      await api<{ ok: boolean }>(`/v1/admin/events/${eventId}/announcements`, {
        method: 'POST',
        body: { severity: announce.severity, body: announce.body.trim(), audience: announce.audience },
      })
      setAnnounce({ severity: 'info', audience: 'all', body: '' })
      setAnnounceDone(
        announce.audience === 'all'
          ? 'Announcement published to every signed-in console.'
          : `Announcement published to the ${announce.audience} audience only.`,
      )
    } catch (err) {
      setError(adminErrorText(err))
    } finally {
      setBusy(false)
    }
  }

  if (q.isLoading) return <LoadingShell label="Loading live ops" />
  if (q.isError) return <ErrorBanner error={q.error} onRetry={() => void q.refetch()} />
  if (!q.data) return null

  const live = q.data
  const subCounts = Object.entries(live.submission_counts)

  return (
    <div className="stack">
      {error && <ErrorBanner error={new ApiRequestError({ code: 'OPERATION', serverMessage: error })} />}
      {releaseNotice && <div className="banner banner-tone-ok" role="status">{releaseNotice}</div>}
      <StepUpPanel
        stepUpUntil={stepUpUntil}
        onStepUp={setStepUpUntil}
        nowMs={nowMs}
        note="Stage evaluation and results publication require a recent password confirmation."
      />

      <Panel
        exhibit="EX-02"
        title="Live operations"
        actions={<Chip tone="signal" size="lg">auto-refresh 5s</Chip>}
      >
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: 12, marginBottom: 14 }}>
          <div className="panel-2" style={{ padding: 12 }}>
            <span className="overline" style={{ display: 'block' }}>Teams</span>
            <span className="mono" style={{ fontSize: 22 }}>{live.teams}</span>
          </div>
          <div className="panel-2" style={{ padding: 12 }}>
            <span className="overline" style={{ display: 'block' }}>Participants</span>
            <span className="mono" style={{ fontSize: 22 }}>{live.participants_online_estimate}</span>
            <div className="muted small">accounts in teams</div>
          </div>
          <div className="panel-2" style={{ padding: 12 }}>
            <span className="overline" style={{ display: 'block' }}>Review backlog</span>
            <span className="mono" style={{ fontSize: 22, color: live.review_backlog > 10 ? 'var(--warn)' : 'var(--paper)' }}>{live.review_backlog}</span>
            <div className="muted small">open items</div>
          </div>
          <div className="panel-2" style={{ padding: 12 }}>
            <span className="overline" style={{ display: 'block' }}>Oldest queued job</span>
            <span className="mono" style={{ fontSize: 22 }}>{live.job_queue.oldest_queued_age_s}s</span>
            <div className="muted small">dead letters: {live.job_queue.dead_letters}</div>
          </div>
          <div className="panel-2" style={{ padding: 12 }}>
            <span className="overline" style={{ display: 'block' }}>Databases</span>
            <span style={{ display: 'flex', gap: 6, marginTop: 4 }}>
              <StatusChip value={live.health.database_app} />
              <StatusChip value={live.health.database_gt} />
            </span>
          </div>
        </div>
        <div className="ruled">
          {subCounts.length === 0 && <p className="muted small" style={{ padding: '8px 0' }}>No submissions recorded for this event yet.</p>}
          {subCounts.map(([status, count]) => (
            <KVRow key={status} k={`submissions: ${status.replaceAll('_', ' ')}`} v={String(count)} />
          ))}
        </div>
        <div style={{ marginTop: 10 }}>
          <span className="overline" style={{ display: 'block', marginBottom: 6 }}>Kill switches (deployment settings)</span>
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            {Object.entries(live.kill_switches).map(([k, v]) => (
              <Chip key={k} tone={v ? 'ok' : 'muted'}>{k.replaceAll('_', ' ')}: {v ? 'on' : 'off'}</Chip>
            ))}
          </div>
        </div>
      </Panel>

      <Panel exhibit="EX-03" title="Stage control">
        {live.stages.length === 0 && (
          <EmptyState
            title="No stages configured"
            note="Create a stage for this event via POST /admin/events/{id}/stages before the round can be sealed, armed and started."
          />
        )}
        <div className="stack" style={{ gap: 14 }}>
          {live.stages.map((st) => {
            const actions = STAGE_ACTIONS[st.status] ?? []
            // Mirror the backend StageControlIn reason contract (3..500) so
            // the UI gate cannot pass a payload the server rejects (m5):
            // a 1-2 char reason used to pass here and 422 server-side.
            const reasonText = (reasons[st.id] ?? '').trim()
            const reasonOk = reasonText.length >= 3 && reasonText.length <= 500
            // PDF-NIT-14: extend needs a parsed number in the backend's
            // 1..3600 window; the raw string is not trusted for truthiness.
            const extendRaw = extendSeconds[st.id] ?? ''
            const extendValue = Number(extendRaw)
            const extendOk = extendRaw.trim() !== '' && Number.isFinite(extendValue) && extendValue >= 1 && extendValue <= 3600
            return (
              <div key={st.id} className="panel-2" style={{ padding: 14, display: 'grid', gap: 10 }}>
                <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
                  <span style={{ fontWeight: 600 }}>{st.name}</span>
                  <StatusChip value={st.status} size="lg" />
                  <span className="muted small mono">
                    {st.starts_at ? `start ${fmtDateTime(st.starts_at)}` : 'not started'} {'·'} {st.ends_at ? `end ${fmtDateTime(st.ends_at)}` : 'no end'}
                  </span>
                  <span className="stage-flow" style={{ marginLeft: 'auto' }}>id {st.id.slice(0, 8)}</span>
                </div>
                <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'flex-end' }}>
                  <div className="field" style={{ flex: '1 1 240px' }}>
                    <label className="field-label" htmlFor={`reason-${st.id}`}>Reason code (3-500 chars, required)</label>
                    <input
                      id={`reason-${st.id}`}
                      className="input mono-input"
                      value={reasons[st.id] ?? ''}
                      onChange={(e) => setReasons((r) => ({ ...r, [st.id]: e.target.value }))}
                      placeholder="e.g. TEC-104 projector outage"
                    />
                  </div>
                  <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
                    {actions.map((a) =>
                      a === 'end' ? (
                        <ConfirmButton key={a} label={ACTION_LABELS[a]} confirmLabel="End round" variant="danger" disabled={busy || !reasonOk || !elevated} onConfirm={() => void stageAction(st.id, a)} title={!elevated ? 'Requires recent password confirmation' : undefined} />
                      ) : (
                        <Button key={a} size="sm" disabled={busy || !reasonOk || !elevated} title={!elevated ? 'Requires recent password confirmation' : undefined} onClick={() => void stageAction(st.id, a)}>
                          {ACTION_LABELS[a]}
                        </Button>
                      ),
                    )}
                    {(st.status === 'active' || st.status === 'paused') && (
                      <span style={{ display: 'inline-flex', gap: 6, alignItems: 'center' }}>
                        <input
                          className="input mono-input"
                          style={{ width: 90 }}
                          type="number"
                          min={1}
                          max={3600}
                          aria-label={`Extend stage ${st.name} by seconds`}
                          placeholder="+sec"
                          value={extendRaw}
                          onChange={(e) => setExtendSeconds((s) => ({ ...s, [st.id]: e.target.value }))}
                        />
                        <Button
                          size="sm"
                          disabled={busy || !reasonOk || !elevated || !extendOk}
                          onClick={() => void extendStage(st.id)}
                          ariaLabel={`Extend stage ${st.name} by ${Number.isFinite(extendValue) ? extendValue : 0} seconds`}
                          title={!elevated ? 'Requires recent password confirmation' : !extendOk ? 'Enter a whole number of seconds from 1 to 3600' : undefined}
                        >
                          Extend
                        </Button>
                      </span>
                    )}
                  </div>
                </div>
                <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                  <span className="overline">Release</span>
                  {/* PDF-MIN-11: the backend rejects evaluate unless the stage
                      is ended ("Stage must be ended first." VALIDATION_ERROR);
                      there is no re-trigger from evaluating. */}
                  <Button size="sm" disabled={busy || !elevated || st.status !== 'ended'} onClick={() => void release(st.id, 'evaluate')} title={!elevated ? 'Requires recent password confirmation' : st.status !== 'ended' ? 'Requires stage status ended' : undefined}>
                    Evaluate
                  </Button>
                  <Button size="sm" variant="primary" disabled={busy || !elevated || !releasable(st)} onClick={() => void release(st.id, 'release')} title={!elevated ? 'Requires recent password confirmation' : 'Available for ended/evaluating stages, unreleased retries, and published stages (re-click re-arms a dead public snapshot job)'}>
                    Release results
                  </Button>
                  {st.results_published_at ? (
                    <span className="muted small">Results published {fmtDateTime(st.results_published_at)}</span>
                  ) : (
                    <span className="muted small">ended {'>'} evaluating {'>'} released {'>'} final</span>
                  )}
                </div>
              </div>
            )
          })}
        </div>
      </Panel>

      <Panel exhibit="EX-04" title="Announcement composer">
        <form onSubmit={postAnnouncement} className="stack" style={{ gap: 12 }}>
          <div style={{ display: 'grid', gridTemplateColumns: '160px 160px 1fr', gap: 12 }}>
            <Field label="Severity" htmlFor="ann-sev">
              <div className="select-wrap">
                <select id="ann-sev" className="select" value={announce.severity} onChange={(e) => setAnnounce({ ...announce, severity: e.target.value })}>
                  <option value="info">info</option>
                  <option value="warning">warning</option>
                  <option value="critical">critical</option>
                </select>
              </div>
            </Field>
            <Field label="Audience" htmlFor="ann-audience" hint="Read side filters by audience (REM-034).">
              <div className="select-wrap">
                <select id="ann-audience" className="select" value={announce.audience} onChange={(e) => setAnnounce({ ...announce, audience: e.target.value })}>
                  <option value="all">all</option>
                  <option value="participants">participants</option>
                  <option value="staff">staff</option>
                </select>
              </div>
            </Field>
            <Field label="Body" htmlFor="ann-body" required hint={`${announce.body.trim().length}/1000`}>
              <textarea id="ann-body" className="textarea" maxLength={1000} value={announce.body} onChange={(e) => setAnnounce({ ...announce, body: e.target.value })} required minLength={3} />
            </Field>
          </div>
          <div style={{ display: 'flex', gap: 10, alignItems: 'center' }}>
            <Button type="submit" variant="primary" disabled={busy || announce.body.trim().length < 3}>Publish announcement</Button>
            {announceDone && <span className="small" style={{ color: 'var(--ok)' }} role="status">{announceDone}</span>}
          </div>
        </form>
      </Panel>
    </div>
  )
}

/* ---------------- readiness ---------------- */

function ReadinessSection({ eventId }: { eventId: string }) {
  const queryClient = useQueryClient()
  const q = useQuery({
    queryKey: ['admin-readiness', eventId],
    queryFn: () => api<{ items: ReadinessItem[] }>(`/v1/admin/events/${eventId}/readiness`),
  })
  const [error, setError] = useState<string | null>(null)
  // Review fix (wave 4, cycle 2): readiness mutations are step-up gated with a
  // mandatory documented reason (ReadinessIn), like every lifecycle mutation.
  const [reason, setReason] = useState('')
  const [stepUpUntil, setStepUpUntil] = useState<number | null>(null)
  const { nowMs, elevated } = useStepUpWindow(stepUpUntil)
  // PDF-NIT-19: per-item busy guard; the Check/Uncheck/N/A buttons used to
  // stay clickable while the request was in flight.
  const [busyKey, setBusyKey] = useState<string | null>(null)

  async function setState(key: string, state: string) {
    if (!elevated) {
      setError('Confirm your password in the step-up panel before changing a readiness item.')
      return
    }
    if (reason.trim().length < 3) {
      setError('A reason of at least 3 characters is required for readiness changes.')
      return
    }
    setError(null)
    setBusyKey(key)
    try {
      await api<{ ok: boolean }>(`/v1/admin/events/${eventId}/readiness/${key}`, {
        method: 'POST',
        body: { state, reason: reason.trim() },
      })
      await queryClient.invalidateQueries({ queryKey: ['admin-readiness', eventId] })
    } catch (err) {
      if (needsStepUp(err)) setStepUpUntil(null)
      setError(adminErrorText(err))
    } finally {
      setBusyKey(null)
    }
  }

  if (q.isLoading) return <LoadingShell label="Loading readiness" />
  if (q.isError) return <ErrorBanner error={q.error} onRetry={() => void q.refetch()} />

  const items = q.data?.items ?? []
  const unchecked = items.filter((i) => i.state === 'unchecked').length

  return (
    <Panel
      exhibit="EX-05"
      title="Readiness gate"
      actions={unchecked > 0 ? <Chip tone="warn" size="lg">{unchecked} unchecked: going live is blocked</Chip> : <Chip tone="ok" size="lg">all checked</Chip>}
    >
      {error && <ErrorBanner error={new ApiRequestError({ code: 'OPERATION', serverMessage: error })} />}
      {items.length > 0 && (
        <div className="stack" style={{ gap: 10, marginBottom: 10 }}>
          <StepUpPanel
            stepUpUntil={stepUpUntil}
            onStepUp={setStepUpUntil}
            nowMs={nowMs}
            note="Readiness changes require identity confirmation and a documented reason."
          />
          <div className="stack" style={{ gap: 6 }}>
            <label className="overline" htmlFor="readiness-reason">Reason for readiness changes (required, 3..500)</label>
            <input
              id="readiness-reason"
              className="input"
              value={reason}
              maxLength={500}
              placeholder="Why is this item changing? Recorded in the audit log."
              onChange={(e) => setReason(e.target.value)}
            />
          </div>
        </div>
      )}
      {items.length === 0 && (
        <EmptyState title="No readiness items" note="The seed script creates the checklist for the event. Every item must be checked before the event can go live." />
      )}
      {items.map((item) => (
        <div key={item.key} className="kv-row" style={{ alignItems: 'center' }}>
          <span style={{ display: 'flex', gap: 10, alignItems: 'center', minWidth: 0 }}>
            <StatusChip value={item.state} />
            <span style={{ minWidth: 0 }}>
              {item.label}
              <span className="muted small mono" style={{ display: 'block' }}>
                {item.key}
                {item.checked_at ? ` · checked ${fmtDateTime(item.checked_at)}` : ''}
              </span>
            </span>
          </span>
          <span style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
            <Button size="sm" disabled={busyKey !== null || item.state === 'checked' || reason.trim().length < 3 || !elevated} onClick={() => void setState(item.key, 'checked')}>Check</Button>
            <Button size="sm" disabled={busyKey !== null || item.state === 'unchecked' || reason.trim().length < 3 || !elevated} onClick={() => void setState(item.key, 'unchecked')}>Uncheck</Button>
            <Button size="sm" disabled={busyKey !== null || item.state === 'na' || reason.trim().length < 3 || !elevated} onClick={() => void setState(item.key, 'na')}>N/A</Button>
          </span>
        </div>
      ))}
    </Panel>
  )
}

/* ---------------- exports + audit ---------------- */

function ExportsSection({ eventId }: { eventId: string }) {
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  async function doExport(kind: 'results' | 'submissions' | 'ledger') {
    setBusy(kind)
    setError(null)
    try {
      const res = await api<ExportFile>(`/v1/admin/events/${eventId}/export/${kind}`)
      downloadCsv(res.filename, res.content)
    } catch (err) {
      setError(adminErrorText(err))
    } finally {
      setBusy(null)
    }
  }

  return (
    <Panel exhibit="EX-06" title="Exports">
      <p className="muted small">CSV downloads generated server-side from the live database.</p>
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
        {(['results', 'submissions', 'ledger'] as const).map((kind) => (
          <Button key={kind} size="sm" disabled={busy !== null} onClick={() => void doExport(kind)}>
            {busy === kind ? 'Preparing' : `Download ${kind}`}
          </Button>
        ))}
      </div>
      {error && <div className="field-error" role="alert" style={{ marginTop: 8 }}>{error}</div>}
    </Panel>
  )
}

function AuditSection() {
  const [actionFilter, setActionFilter] = useState('')
  // Q12 (intentional, no product change): this query intentionally shares the
  // ['admin-audit', ...] key family with the malpractice audit tab (both read
  // GET /v1/admin/audit); the differing member params keep the cache entries
  // separate, and no shared hook was extracted because only these two
  // observers exist.
  const [limit, setLimit] = useState<number>(PAGE_SIZES.audit)
  const q = useQuery({
    queryKey: ['admin-audit', actionFilter, limit],
    queryFn: () => api<{ entries: AuditEntry[] }>(`/v1/admin/audit?limit=${limit}${actionFilter ? `&action=${encodeURIComponent(actionFilter)}` : ''}`),
    refetchInterval: 15_000,
  })
  const [verifyResult, setVerifyResult] = useState<AuditVerifyResult | null>(null)
  const [verifyError, setVerifyError] = useState<string | null>(null)

  async function runVerify() {
    setVerifyError(null)
    try {
      const res = await api<AuditVerifyResult>('/v1/admin/audit/verify')
      setVerifyResult(res)
    } catch (err) {
      setVerifyError(adminErrorText(err))
    }
  }

  return (
    <Panel
      exhibit="EX-07"
      title="Audit log and chain verification"
      actions={
        <span style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
          <input
            className="input mono-input"
            style={{ width: 160 }}
            placeholder="filter by action"
            aria-label="Filter audit log by action"
            value={actionFilter}
            onChange={(e) => setActionFilter(e.target.value)}
          />
          <Button size="sm" onClick={() => void runVerify()}>Verify chain</Button>
        </span>
      }
    >
      {verifyResult && (
        <div className={`banner ${verifyResult.intact ? 'banner-tone-ok' : 'banner-tone-danger'}`} role="status" style={{ marginBottom: 12 }}>
          <span className="banner-title">{verifyResult.intact ? 'Hash chain intact' : 'Chain break detected'}</span>
          <div className="small mono">
            scope {verifyResult.scope} {'·'} entries {verifyResult.entries} {'·'} verified {verifyResult.verified}
            {verifyResult.broken_at ? ` · first break at ${verifyResult.broken_at}` : ''}
          </div>
        </div>
      )}
      {verifyError && <div className="field-error" role="alert" style={{ marginBottom: 8 }}>{verifyError}</div>}

      {q.isLoading && <LoadingShell label="Loading audit log" />}
      {q.isError && <ErrorBanner error={q.error} onRetry={() => void q.refetch()} />}
      {q.data && q.data.entries.length === 0 && <EmptyState title="No audit entries" note="Privileged actions append entries here in newest-first order." />}
      {q.data && q.data.entries.length > 0 && (
        <>
          <div className="table-scroll" style={{ maxHeight: 420, overflowY: 'auto' }}>
            <table className="table" style={{ minWidth: 640 }}>
              <caption className="sr-only">Audit entries, newest first</caption>
              <thead>
                <tr>
                  <th scope="col">Seq</th>
                  <th scope="col">Time</th>
                  <th scope="col">Actor</th>
                  <th scope="col">Action</th>
                  <th scope="col">Entity</th>
                  <th scope="col">Request</th>
                </tr>
              </thead>
              <tbody>
                {q.data.entries.map((e) => (
                  <tr key={e.seq}>
                    <td className="mono small">{e.seq}</td>
                    <td className="mono small">{fmtDateTime(e.ts)}</td>
                    <td className="mono small">{e.actor_role}</td>
                    <td className="mono small" style={{ color: 'var(--signal)' }}>{e.action}</td>
                    <td className="mono small" style={{ maxWidth: 220, wordBreak: 'break-all' }}>{e.entity_type}:{e.entity_id ? e.entity_id.slice(0, 13) : '-'}</td>
                    <td className="mono small">{e.request_id}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div style={{ display: 'flex', gap: 8, alignItems: 'center', marginTop: 10 }}>
            <span className="muted small">showing {q.data.entries.length}</span>
            {/* R4: disable at the 500-row clamp; the endpoint caps the view so
                more clicks would only refetch the same window. */}
            <Button
              size="sm"
              disabled={limit >= PAGE_SIZES.auditCap}
              onClick={() => setLimit((l) => nextAuditLimit(l))}
              title={limit >= PAGE_SIZES.auditCap ? `The audit view is capped at ${PAGE_SIZES.auditCap} entries; use the action filter to narrow it` : undefined}
            >
              Load more
            </Button>
          </div>
        </>
      )}
    </Panel>
  )
}

/* ---------------- disputes ---------------- */

function DisputesSection() {
  const queryClient = useQueryClient()
  const pageSize = PAGE_SIZES.disputes
  const q = useInfiniteQuery({
    queryKey: ['admin-disputes'],
    queryFn: ({ pageParam }) =>
      api<{ disputes: Dispute[]; total: number; limit: number; offset: number }>(
        `/v1/admin/disputes?limit=${pageSize}&offset=${pageParam}`,
      ),
    initialPageParam: 0,
    getNextPageParam: (lastPage) =>
      lastPage.offset + lastPage.disputes.length < lastPage.total
        ? lastPage.offset + lastPage.disputes.length
        : undefined,
    refetchInterval: 20_000,
  })
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [forms, setForms] = useState<Record<string, { outcome: string; resolution: string; adjust: string }>>({})
  // Review fix (wave 4, cycle 2): dispute resolution is step-up gated and the
  // backend requires resolution 3..2000 (DisputeResolveIn).
  const [stepUpUntil, setStepUpUntil] = useState<number | null>(null)
  const { nowMs, elevated } = useStepUpWindow(stepUpUntil)

  // DisputeResolveIn.adjust_points: a finite decimal within the NUMERIC(10,2)
  // ledger domain (|x| <= 99999999.99); an omitted value means no adjustment.
  // Two decimals are required client-side like every sibling points input.
  const ADJUST_BOUNDS = { min: -99_999_999.99, max: 99_999_999.99 }

  async function resolve(id: string) {
    const f = forms[id]
    if (!f?.outcome) return
    if (f.resolution.trim().length < 3) {
      setError('A resolution note of at least 3 characters is required.')
      return
    }
    if (f.adjust !== '' && !pointsInputValid(f.adjust, ADJUST_BOUNDS)) {
      setError('Adjust points must be a decimal with at most two fraction digits within +/-99999999.99.')
      return
    }
    if (!elevated) {
      setError('Confirm your password in the step-up panel before resolving a dispute.')
      return
    }
    setBusy(id)
    setError(null)
    try {
      await api<{ ok: boolean }>(`/v1/admin/disputes/${id}/resolve`, {
        method: 'POST',
        body: {
          outcome: f.outcome,
          resolution: f.resolution.trim(),
          adjust_points: f.adjust !== '' ? Number(f.adjust) : undefined,
        },
      })
      await queryClient.invalidateQueries({ queryKey: ['admin-disputes'] })
    } catch (err) {
      if (needsStepUp(err)) setStepUpUntil(null)
      setError(adminErrorText(err))
    } finally {
      setBusy(null)
    }
  }

  if (q.isLoading) return <LoadingShell label="Loading disputes" />
  if (q.isError) return <ErrorBanner error={q.error} onRetry={() => void q.refetch()} />

  const disputes = q.data?.pages.flatMap((page) => page.disputes) ?? []
  const total = q.data?.pages[0]?.total ?? 0

  return (
    <Panel exhibit="EX-08" title="Disputes">
      {error && <ErrorBanner error={new ApiRequestError({ code: 'OPERATION', serverMessage: error })} />}
      {disputes.length > 0 && (
        <StepUpPanel
          stepUpUntil={stepUpUntil}
          onStepUp={setStepUpUntil}
          nowMs={nowMs}
          note="Dispute resolution requires identity confirmation."
        />
      )}
      {disputes.length === 0 && <EmptyState title="No disputes filed" note="Teams can dispute released results within the announced window; filings appear here." />}
      {disputes.map((d) => {
        const open = !['upheld', 'rejected'].includes(d.status)
        const f = forms[d.id] ?? { outcome: '', resolution: '', adjust: '' }
        return (
          <div key={d.id} className="panel-2" style={{ padding: 14, marginBottom: 12, display: 'grid', gap: 10 }}>
            <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
              <StatusChip value={d.status} />
              <span className="mono small" style={{ color: 'var(--signal)' }}>{d.receipt_code}</span>
              <span className="small">{d.title}</span>
              <span className="muted small mono" style={{ marginLeft: 'auto' }}>{fmtDateTime(d.created_at)}</span>
            </div>
            <p className="small" style={{ margin: 0 }}>{d.statement}</p>
            {open ? (
              <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'flex-end' }}>
                <div className="field" style={{ width: 160 }}>
                  <label className="field-label" htmlFor={`out-${d.id}`}>Outcome</label>
                  <div className="select-wrap">
                    <select id={`out-${d.id}`} className="select" value={f.outcome} onChange={(e) => setForms((m) => ({ ...m, [d.id]: { ...f, outcome: e.target.value } }))}>
                      <option value="">Select</option>
                      <option value="upheld">upheld</option>
                      <option value="rejected">rejected</option>
                    </select>
                  </div>
                </div>
                <div className="field" style={{ flex: '1 1 220px' }}>
                  <label className="field-label" htmlFor={`res-${d.id}`}>Resolution note</label>
                  {/* PDF-NIT-13: the backend bounds the note at 3..2000. */}
                  <input id={`res-${d.id}`} className="input" maxLength={2000} value={f.resolution} onChange={(e) => setForms((m) => ({ ...m, [d.id]: { ...f, resolution: e.target.value } }))} />
                </div>
                <div className="field" style={{ width: 140 }}>
                  <label className="field-label" htmlFor={`adj-${d.id}`}>Adjust points</label>
                  <input id={`adj-${d.id}`} className="input mono-input" type="number" step="0.5" placeholder="0" value={f.adjust} onChange={(e) => setForms((m) => ({ ...m, [d.id]: { ...f, adjust: e.target.value } }))} />
                  {/* R4: same two-decimal gate as the manual adjustment form. */}
                  {f.adjust !== '' && !pointsInputValid(f.adjust, ADJUST_BOUNDS) && (
                    <div className="field-error" role="alert">Two decimals max, within +/-99999999.99.</div>
                  )}
                </div>
                <ConfirmButton
                  label="Resolve"
                  confirmLabel="Confirm resolve"
                  variant="primary"
                  disabled={busy === d.id || !f.outcome || f.resolution.trim().length < 3 || (f.adjust !== '' && !pointsInputValid(f.adjust, ADJUST_BOUNDS)) || !elevated}
                  onConfirm={() => void resolve(d.id)}
                  title={
                    !elevated
                      ? 'Requires identity confirmation above'
                      : f.adjust !== '' && !pointsInputValid(f.adjust, ADJUST_BOUNDS)
                        ? 'Adjust points must be a decimal with at most two fraction digits within +/-99999999.99'
                        : undefined
                  }
                />
              </div>
            ) : (
              <Chip tone="muted">resolved</Chip>
            )}
          </div>
        )
      })}
      {disputes.length > 0 && (
        <div style={{ display: 'flex', gap: 8, alignItems: 'center', marginTop: 10 }}>
          <span className="muted small">Showing {disputes.length} of {total}</span>
          {q.hasNextPage && (
            <Button size="sm" disabled={q.isFetchingNextPage} onClick={() => void q.fetchNextPage()}>
              {q.isFetchingNextPage ? 'Loading' : 'Load more'}
            </Button>
          )}
        </div>
      )}
    </Panel>
  )
}

/* ---------------- rescore (REM-007) ---------------- */

function RescoreSection() {
  const [submissionId, setSubmissionId] = useState('')
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [done, setDone] = useState<string | null>(null)
  const [stepUpUntil, setStepUpUntil] = useState<number | null>(null)
  const { nowMs, elevated } = useStepUpWindow(stepUpUntil)

  async function rescore() {
    setBusy(true)
    setError(null)
    setDone(null)
    try {
      await api<{ ok: boolean; submission_id: string }>(`/v1/admin/submissions/${submissionId.trim()}/rescore`, {
        method: 'POST',
        body: { reason: reason.trim() },
      })
      setDone(`Rescore accepted (202). The submission resets to received and the evaluator re-runs it. Check live ops for the queued job.`)
      setSubmissionId('')
      setReason('')
    } catch (err) {
      if (needsStepUp(err)) setStepUpUntil(null)
      setError(adminErrorText(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Panel exhibit="EX-12" title="Rescore a terminal submission" actions={!elevated ? <StepUpGateHint /> : undefined}>
      <StepUpPanel
        stepUpUntil={stepUpUntil}
        onStepUp={setStepUpUntil}
        nowMs={nowMs}
        note="Rescoring requires a fresh password confirmation. Only terminal bug_report submissions on unpublished stages qualify."
      />
      {done && <div className="banner banner-tone-ok" role="status">{done}</div>}
      {error && <ErrorBanner error={new ApiRequestError({ code: 'RESCORE', serverMessage: error })} />}
      <form
        onSubmit={(e) => { e.preventDefault(); if (elevated && submissionId.trim() && reason.trim().length >= 3) void rescore() }}
        className="stack"
        style={{ gap: 12 }}
      >
        <Field label="Submission id" htmlFor="rescore-sub" required hint="The receipt or submission UUID; a terminal bug_report on an unpublished stage.">
          <input id="rescore-sub" className="input mono-input" value={submissionId} onChange={(e) => setSubmissionId(e.target.value)} required />
        </Field>
        <Field label="Reason (audited)" htmlFor="rescore-reason" required hint={`${reason.trim().length}/500 (3 to 500 characters)`}>
          <input id="rescore-reason" className="input" minLength={3} maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} required />
        </Field>
        <div>
          <Button type="submit" variant="primary" disabled={busy || !elevated || !submissionId.trim() || reason.trim().length < 3}>
            {busy ? 'Requesting' : 'Request rescore'}
          </Button>
          <span className="muted small" style={{ marginLeft: 10 }}>
            Audited as scoring.rescore_requested; the ledger stays append-only.
          </span>
        </div>
      </form>
    </Panel>
  )
}

/* ---------------- system health ---------------- */

function SystemHealthSection() {
  const q = useQuery({
    queryKey: ['admin-health'],
    queryFn: () => api<SystemHealth>('/v1/admin/system/health'),
    refetchInterval: 10_000,
  })
  if (q.isLoading) return <LoadingShell label="Loading system health" />
  if (q.isError) return <ErrorBanner error={q.error} onRetry={() => void q.refetch()} />
  if (!q.data) return null
  const h = q.data
  return (
    <Panel exhibit="EX-09" title="System health">
      <div className="ruled">
        <KVRow k="database app" v={<StatusChip value={h.databases.app} />} mono={false} />
        <KVRow k="database gt (ground truth)" v={<StatusChip value={h.databases.gt} />} mono={false} />
        {Object.entries(h.jobs).map(([status, count]) => (
          <KVRow key={status} k={`jobs: ${status.replaceAll('_', ' ')}`} v={String(count)} />
        ))}
        <KVRow k="oldest queued job" v={`${h.oldest_queued_job_age_s}s`} />
        <KVRow k="profile" v={h.profile} />
        <KVRow k="environment" v={h.environment} />
        <KVRow k="runner" v={h.runner_enabled ? 'enabled' : 'disabled'} />
        <KVRow k="ai assessment" v={h.ai_assessment_enabled ? 'enabled' : 'disabled'} />
      </div>
      <p className="muted small" style={{ marginTop: 10 }}>
        Code execution is disabled in this deployment (ADR-010); reports are scored by reviewers and organizer-run
        tests. The runner line shows the EFFECTIVE state: the deployment ceiling AND the runtime kill switch below.
      </p>
    </Panel>
  )
}

/* ---------------- reviewer workload (REM-027) ---------------- */

function ReviewerWorkloadSection() {
  // GET /v1/review/queue (staff-monitorable per the DEC-6 role matrix; claim/
  // decide/release are reviewer-only) already returns a filter-matched
  // `total`; that count is the reviewer workload summary. Per-status detail
  // would need status-filtered calls, so this card stays at one fetch.
  const openQ = useQuery({
    queryKey: ['admin-review-workload'],
    queryFn: () => api<{ total: number }>('/v1/review/queue?limit=1'),
    refetchInterval: 15_000,
  })
  if (openQ.isLoading) return <LoadingShell label="Loading reviewer workload" />
  if (openQ.isError) return <ErrorBanner error={openQ.error} onRetry={() => void openQ.refetch()} />
  const total = openQ.data?.total ?? 0
  return (
    <Panel exhibit="EX-10" title="Reviewer workload">
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: 12 }}>
        <div className="panel-2" style={{ padding: 12 }}>
          <span className="overline" style={{ display: 'block' }}>Actionable review items</span>
          <span className="mono" style={{ fontSize: 22, color: total > 10 ? 'var(--warn)' : 'var(--paper)' }}>{total}</span>
          <div className="muted small">open or claimed</div>
        </div>
      </div>
      <p className="muted small" style={{ marginTop: 10 }}>
        Counts actionable review items (open or claimed) from the reviewer queue; the review tools live under the
        reviewer console. Refreshes every 15 seconds.
      </p>
    </Panel>
  )
}

/* ---------------- operator kill switches (REM-036) ---------------- */

function OperatorKillSwitchesSection({ role }: { role: Role | null }) {
  const isAdmin = role === 'admin'
  const queryClient = useQueryClient()
  const [stepUpUntil, setStepUpUntil] = useState<number | null>(null)
  const { nowMs } = useStepUpWindow(stepUpUntil)
  const [reason, setReason] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const q = useQuery({
    queryKey: ['admin-ops-flags'],
    queryFn: () => api<{ flags: FeatureFlag[] }>('/v1/ops/flags'),
    refetchInterval: 15_000,
    // R4-M3: the flip route (POST /v1/admin/ops/flags/{name}) is admin-only
    // (admin_step_up_verified); keep the read disabled for other roles too so
    // the panel fires nothing the operator cannot act on.
    enabled: isAdmin,
  })

  async function flip(name: string, enabled: boolean) {
    if (!reason.trim()) {
      setError('A reason is required for every flag change (it is written to the audit trail).')
      return
    }
    setBusy(name)
    setError(null)
    try {
      await api(`/v1/admin/ops/flags/${name}`, { method: 'POST', body: { enabled, reason: reason.trim() } })
      await queryClient.invalidateQueries({ queryKey: ['admin-ops-flags'] })
      await queryClient.invalidateQueries({ queryKey: ['admin-health'] })
      setReason('')
    } catch (err) {
      if (needsStepUp(err)) setStepUpUntil(null)
      setError(adminErrorText(err))
    } finally {
      setBusy(null)
    }
  }

  // R4-M3: the flip route (POST /v1/admin/ops/flags/{name}) is admin-only
  // (admin_step_up_verified), so organizers would only ever see controls that
  // 403; render the muted explanation instead of the panel body.
  if (!isAdmin) {
    return (
      <Panel exhibit="EX-11" title="Operator kill switches">
        <p className="muted small">Kill switch changes require an administrator. Runtime feature flags stay read-only for organizers; ask an administrator to flip a flag (audited, step-up protected).</p>
      </Panel>
    )
  }

  return (
    <Panel exhibit="EX-11" title="Operator kill switches">
      <StepUpPanel stepUpUntil={stepUpUntil} onStepUp={setStepUpUntil} nowMs={nowMs} note="Flag changes require a fresh password confirmation, valid for 5 minutes." />
      {q.isLoading && <LoadingShell label="Loading feature flags" />}
      {q.isError && <ErrorBanner error={q.error} onRetry={() => void q.refetch()} />}
      {q.data && (
        <>
          <div className="ruled">
            {q.data.flags.map((f) => (
              <KVRow
                key={f.name}
                k={f.name.replaceAll('flag_', '').replaceAll('_', ' ')}
                v={
                  <span style={{ display: 'inline-flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
                    <Chip tone={f.effective_enabled ? 'ok' : 'warn'}>{f.effective_enabled ? 'on' : 'off'}</Chip>
                    {!f.ceiling_enabled && <Chip tone="muted" title="The environment ceiling denies this capability; it cannot be enabled at runtime">locked by config</Chip>}
                    {f.overlay_enabled === false && <Chip tone="warn" title={f.reason ?? undefined}>runtime off</Chip>}
                    <ConfirmButton
                      label={busy === f.name ? 'Working' : f.effective_enabled ? 'Disable' : 'Enable'}
                      onConfirm={() => void flip(f.name, !f.effective_enabled)}
                      disabled={busy !== null || (!f.effective_enabled && !f.ceiling_enabled)}
                      title={!f.effective_enabled && !f.ceiling_enabled ? 'The boot configuration denies this capability; a runtime flip cannot enable it' : 'Requires a reason and identity confirmation'}
                    />
                  </span>
                }
                mono={false}
              />
            ))}
          </div>
          <div className="field" style={{ marginTop: 12 }}>
            <label className="field-label" htmlFor="flag-reason">Reason for the next change (required, audited)</label>
            <input
              id="flag-reason"
              className="input"
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              maxLength={500}
              placeholder="e.g. incident I-12: pausing intake while the queue drains"
            />
          </div>
          {error && (
            <div className="field-error" role="alert" style={{ marginTop: 8 }}>
              {error}
            </div>
          )}
          <p className="muted small" style={{ marginTop: 10 }}>
            Runtime switches can only disable a capability (submissions, disputes, auto-submit, hidden tests, the
            runner, AI assessment); the environment ceiling in the deployment configuration stays the fail-closed
            limit. Every change is written to the audit trail and reaches the worker on its next cycle.
          </p>
        </>
      )}
    </Panel>
  )
}

/* ---------------- four-level operations (AUD-004) ---------------- */

/*
 * Backend contract: backend/app/routers/admin_levels.py. Every route in this
 * family is require_organizer, so organizer and admin may act while every
 * other principal is 403; the section renders nothing for those roles and
 * keeps its queries disabled instead of firing requests the server rejects.
 * Bootstrap, progress and the auto-submit trigger need no step-up; repository
 * option writes and per-team lock overrides do (ADMIN_STEP_UP_REQUIRED) and
 * both carry an audited reason.
 */

/** POST /v1/admin/events/{id}/levels/bootstrap: create the missing level stages. */
export function postLevelBootstrap(eventId: string): Promise<{ ok: boolean; created: number }> {
  return api(`/v1/admin/events/${eventId}/levels/bootstrap`, { method: 'POST', body: {} })
}

/** POST /v1/admin/events/{id}/repo-options: upsert one repository option (step-up). */
export function postRepoOption(
  eventId: string,
  body: { option_key: string; label: string; description: string; challenge_version_id: string },
): Promise<{ ok: boolean }> {
  return api(`/v1/admin/events/${eventId}/repo-options`, { method: 'POST', body })
}

/** POST /v1/admin/teams/{team_id}/repo-lock: organizer lock override (step-up). */
export function postRepoLockOverride(
  teamId: string,
  body: { option_key: string; reason: string },
): Promise<{ ok: boolean; team_id: string; option: string }> {
  return api(`/v1/admin/teams/${teamId}/repo-lock`, { method: 'POST', body })
}

/** POST /v1/admin/jobs/auto-submit: enqueue the auto-submit scan now. */
export function postAutoSubmitScan(): Promise<{ ok: boolean; job_id: string }> {
  return api('/v1/admin/jobs/auto-submit', { method: 'POST', body: {} })
}

interface RepoOptionForm {
  optionKey: string
  label: string
  description: string
  versionId: string
}

interface OverrideForm {
  optionKey: string
  reason: string
}

const EMPTY_OPTION_FORM: RepoOptionForm = { optionKey: '', label: '', description: '', versionId: '' }

export function LevelOperationsSection({ eventId, role }: { eventId: string; role: Role | null }) {
  const queryClient = useQueryClient()
  const canOperate = role === 'organizer' || role === 'admin'
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [stepUpUntil, setStepUpUntil] = useState<number | null>(null)
  const { nowMs, elevated } = useStepUpWindow(stepUpUntil)
  const [optionForm, setOptionForm] = useState<RepoOptionForm>(EMPTY_OPTION_FORM)
  const [overrideForms, setOverrideForms] = useState<Record<string, OverrideForm>>({})

  // Shared observer (see useAdminLive): one queryFn, one polling contract.
  // The component body still returns null when !canOperate, and the fetch
  // itself is driven by the always-mounted LiveOpsSection observer.
  const liveQ = useAdminLive(eventId, 5_000)
  const progressQ = useQuery({
    queryKey: ['admin-level-progress', eventId],
    queryFn: () => api<AdminProgressResponse>(`/v1/admin/events/${eventId}/progress`),
    refetchInterval: 15_000,
    enabled: canOperate,
  })
  const versionsQ = useQuery({
    queryKey: ['admin-challenge-versions', eventId],
    queryFn: () => api<{ challenges: ChallengeVersionRow[] }>(`/v1/admin/events/${eventId}/challenges`),
    enabled: canOperate,
  })

  if (!canOperate) return null

  const levelStages = (liveQ.data?.stages ?? [])
    .filter((st) => st.kind === 'level')
    .slice()
    .sort((a, b) => a.ordinal - b.ordinal)
  const levelCount = progressQ.data?.level_count ?? 4
  const levelNos = Array.from({ length: levelCount }, (_, i) => i + 1)
  const teams = progressQ.data?.teams ?? []
  const versions = versionsQ.data?.challenges ?? []
  const optionUsage = new Map<string, { locked: number; overrides: number }>()
  for (const t of teams) {
    if (!t.repo_option) continue
    const usage = optionUsage.get(t.repo_option) ?? { locked: 0, overrides: 0 }
    usage.locked += 1
    if (t.lock_source === 'admin_override') usage.overrides += 1
    optionUsage.set(t.repo_option, usage)
  }

  async function runBootstrap() {
    setBusy('bootstrap')
    setError(null)
    setNotice(null)
    try {
      const res = await postLevelBootstrap(eventId)
      setNotice(
        res.created > 0
          ? `Created ${res.created} level stages for this event.`
          : 'Every level stage for this event already exists; nothing was created.',
      )
      await queryClient.invalidateQueries({ queryKey: ['admin-live', eventId] })
    } catch (err) {
      if (needsStepUp(err)) setStepUpUntil(null)
      setError(adminErrorText(err))
    } finally {
      setBusy(null)
    }
  }

  async function saveOption(e: React.FormEvent) {
    e.preventDefault()
    if (!elevated) {
      setError('Confirm your password in the step-up panel before saving repository options.')
      return
    }
    if (!optionForm.versionId) {
      setError('Select the challenge version this repository option binds to.')
      return
    }
    setBusy('repo-option')
    setError(null)
    setNotice(null)
    try {
      await postRepoOption(eventId, {
        option_key: optionForm.optionKey.trim(),
        label: optionForm.label.trim(),
        description: optionForm.description.trim(),
        challenge_version_id: optionForm.versionId,
      })
      setNotice(`Repository option ${optionForm.optionKey.trim()} saved and bound to the selected challenge version.`)
      setOptionForm(EMPTY_OPTION_FORM)
      await queryClient.invalidateQueries({ queryKey: ['admin-level-progress', eventId] })
    } catch (err) {
      if (needsStepUp(err)) setStepUpUntil(null)
      setError(adminErrorText(err))
    } finally {
      setBusy(null)
    }
  }

  async function overrideLock(team: AdminProgressTeam, optionKey: string, reason: string) {
    if (!elevated) {
      setError('Confirm your password in the step-up panel before overriding a repository lock.')
      return
    }
    setBusy(team.team_id)
    setError(null)
    setNotice(null)
    try {
      const res = await postRepoLockOverride(team.team_id, { option_key: optionKey.trim(), reason: reason.trim() })
      setNotice(`Repository lock for ${team.team_name} overridden to option ${res.option}.`)
      setOverrideForms((m) => {
        const next = { ...m }
        delete next[team.team_id]
        return next
      })
      await queryClient.invalidateQueries({ queryKey: ['admin-level-progress', eventId] })
      await queryClient.invalidateQueries({ queryKey: ['admin-live', eventId] })
    } catch (err) {
      if (needsStepUp(err)) setStepUpUntil(null)
      setError(adminErrorText(err))
    } finally {
      setBusy(null)
    }
  }

  async function runAutoSubmit() {
    setBusy('auto-submit')
    setError(null)
    setNotice(null)
    try {
      const res = await postAutoSubmitScan()
      setNotice(`Auto-submit scan queued as job ${res.job_id.slice(0, 8)}. The worker runs it on its next pass.`)
      await queryClient.invalidateQueries({ queryKey: ['admin-level-progress', eventId] })
    } catch (err) {
      if (needsStepUp(err)) setStepUpUntil(null)
      setError(adminErrorText(err))
    } finally {
      setBusy(null)
    }
  }

  return (
    <div className="stack" aria-label="Four-level operations">
      {error && <ErrorBanner error={new ApiRequestError({ code: 'OPERATION', serverMessage: error })} />}
      {notice && (
        <div className="banner banner-tone-ok" role="status">
          <span className="banner-title">Operation recorded</span>
          <div className="small">{notice}</div>
        </div>
      )}
      <StepUpPanel
        stepUpUntil={stepUpUntil}
        onStepUp={setStepUpUntil}
        nowMs={nowMs}
        note="Repository option changes and repository lock overrides require a fresh password confirmation, valid for 5 minutes."
      />

      <Panel
        exhibit="EX-12"
        title="Four-level bootstrap"
        actions={
          <Chip tone={levelStages.length >= levelCount ? 'ok' : 'warn'} size="lg">
            {levelStages.length} of {levelCount} level stages
          </Chip>
        }
      >
        <p className="muted small">
          Creates the four level stages for this event when they are missing. Existing stages are left untouched, so
          the action is safe to repeat. New stages start in draft status with the standard level names.
        </p>
        {liveQ.isLoading && <LoadingShell label="Loading level stages" />}
        {liveQ.isError && <ErrorBanner error={liveQ.error} onRetry={() => void liveQ.refetch()} />}
        {liveQ.data && levelStages.length === 0 && (
          <EmptyState
            title="No level stages yet"
            note="Bootstrap the four levels before teams can progress past level 1. The stage control panel above drives each stage afterwards."
          />
        )}
        {levelStages.length > 0 && (
          <div className="ruled">
            {levelStages.map((st) => (
              <KVRow
                key={st.id}
                k={`level ${st.ordinal}`}
                mono={false}
                v={
                  <span style={{ display: 'inline-flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                    <StatusChip value={st.status} />
                    <span className="small">{st.name}</span>
                  </span>
                }
              />
            ))}
          </div>
        )}
        <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap', marginTop: 10 }}>
          <Button size="sm" disabled={busy !== null} onClick={() => void runBootstrap()}>
            {busy === 'bootstrap' ? 'Bootstrapping' : 'Bootstrap level stages'}
          </Button>
          <span className="muted small">Creates level stages with ordinals 1 to {levelCount} when missing; no step-up required.</span>
        </div>
      </Panel>

      <Panel exhibit="EX-13" title="Repository options" actions={<StepUpGateHint />}>
        <p className="muted small">
          Each repository option binds one challenge version for this event. Saving an existing option key updates its
          label, description and bound version. Teams choose from these options when they lock their repository.
        </p>
        {versionsQ.isError && <ErrorBanner error={versionsQ.error} onRetry={() => void versionsQ.refetch()} />}
        {versionsQ.data && versions.length === 0 && (
          <p className="muted small">
            No challenge versions exist for this event yet. Create one under <Link to="/admin/challenges">challenge tools</Link> before
            binding repository options.
          </p>
        )}
        {optionUsage.size > 0 ? (
          <div className="ruled">
            {[...optionUsage.entries()].map(([key, usage]) => (
              <KVRow
                key={key}
                k={`option ${key} in use`}
                v={`${usage.locked} team${usage.locked === 1 ? '' : 's'}, ${usage.overrides} organizer override${usage.overrides === 1 ? '' : 's'}`}
              />
            ))}
          </div>
        ) : progressQ.data ? (
          <p className="muted small">No team has locked a repository option for this event yet.</p>
        ) : null}
        <form onSubmit={saveOption} className="stack panel-2" style={{ gap: 12, padding: 14, marginTop: 14 }} aria-label="Save repository option">
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 12 }}>
            <Field label="Option key" htmlFor="rop-key" required hint="Short key teams see, up to 10 characters.">
              <input
                id="rop-key"
                className="input mono-input"
                value={optionForm.optionKey}
                onChange={(e) => setOptionForm({ ...optionForm, optionKey: e.target.value })}
                required
                minLength={1}
                maxLength={10}
                placeholder="e.g. marina"
              />
            </Field>
            <Field label="Label" htmlFor="rop-label" required>
              <input
                id="rop-label"
                className="input"
                value={optionForm.label}
                onChange={(e) => setOptionForm({ ...optionForm, label: e.target.value })}
                required
                minLength={1}
                maxLength={160}
                placeholder="e.g. Marina clean tree"
              />
            </Field>
            <Field label="Description" htmlFor="rop-desc" hint="Shown to teams, up to 2000 characters.">
              <textarea
                id="rop-desc"
                className="textarea"
                maxLength={2000}
                value={optionForm.description}
                onChange={(e) => setOptionForm({ ...optionForm, description: e.target.value })}
              />
            </Field>
            <Field label="Challenge version" htmlFor="rop-version" required hint="The challenge version this option serves to teams.">
              <div className="select-wrap">
                <select
                  id="rop-version"
                  className="select"
                  value={optionForm.versionId}
                  onChange={(e) => setOptionForm({ ...optionForm, versionId: e.target.value })}
                  required
                  disabled={versions.length === 0}
                >
                  <option value="">Select version</option>
                  {versions.map((cv) => (
                    <option key={cv.id} value={cv.id}>
                      {cv.slug} v{cv.version} ({cv.status})
                    </option>
                  ))}
                </select>
              </div>
            </Field>
          </div>
          <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
            <Button
              type="submit"
              variant="primary"
              disabled={busy !== null || !elevated || !optionForm.optionKey.trim() || !optionForm.label.trim() || !optionForm.versionId}
            >
              Save option
            </Button>
            {!elevated && <span className="muted small">Requires identity confirmation above.</span>}
          </div>
        </form>
      </Panel>

      <Panel exhibit="EX-14" title="Team progress matrix" actions={<Chip tone="signal" size="lg">auto-refresh 15s</Chip>}>
        <p className="muted small">
          Team and member progress across the {levelCount} levels, with each team's repository option and lock source.
          Statuses come from the server; nothing in this panel is stored in the browser.
        </p>
        {progressQ.isLoading && <LoadingShell label="Loading team progress" />}
        {progressQ.isError && <ErrorBanner error={progressQ.error} onRetry={() => void progressQ.refetch()} />}
        {progressQ.data && teams.length === 0 && (
          <EmptyState title="No teams yet" note="Teams appear here once they join the event; their level statuses follow as they progress." />
        )}
        {teams.length > 0 && (
          <div className="stack" style={{ gap: 14 }}>
            {teams.map((t) => {
              const o = overrideForms[t.team_id] ?? { optionKey: t.repo_option ?? '', reason: '' }
              const reasonOk = o.reason.trim().length >= 4
              const keyOk = o.optionKey.trim().length >= 1
              return (
                <div key={t.team_id} className="panel-2" style={{ padding: 14, display: 'grid', gap: 10 }}>
                  <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
                    <span style={{ fontWeight: 600 }}>{t.team_name}</span>
                    {t.repo_option ? (
                      <Chip tone="info">repo {t.repo_option}</Chip>
                    ) : (
                      <Chip tone="muted">no repository locked</Chip>
                    )}
                    {t.lock_source && (
                      <Chip tone={t.lock_source === 'admin_override' ? 'warn' : 'muted'} title={`Lock source: ${t.lock_source}`}>
                        {t.lock_source.replaceAll('_', ' ')}
                      </Chip>
                    )}
                    <span className="muted small mono" style={{ marginLeft: 'auto' }}>{t.team_id.slice(0, 8)}</span>
                  </div>
                  {t.members.length > 0 && (
                    <div className="table-scroll">
                      <table className="table">
                        <caption className="sr-only">Member progress for {t.team_name}</caption>
                        <thead>
                          <tr>
                            <th scope="col">Member</th>
                            <th scope="col">Pointer</th>
                            {levelNos.map((n) => (
                              <th key={n} scope="col">Level {n}</th>
                            ))}
                          </tr>
                        </thead>
                        <tbody>
                          {t.members.map((m) => (
                            <tr key={m.user_id ?? m.name}>
                              <td>{m.name}</td>
                              <td className="mono small">{m.pointer ? `L${m.pointer.level_no} ${m.pointer.node}` : 'not started'}</td>
                              {levelNos.map((n) => (
                                <td key={n}>
                                  <StatusChip value={m.levels[String(n)] ?? 'locked'} />
                                </td>
                              ))}
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                  {t.members.length === 0 && <p className="muted small">No members in this team.</p>}
                  <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'flex-end' }}>
                    <div className="field" style={{ flex: '1 1 150px' }}>
                      <label className="field-label" htmlFor={`ovr-key-${t.team_id}`}>Option key</label>
                      <input
                        id={`ovr-key-${t.team_id}`}
                        className="input mono-input"
                        maxLength={10}
                        value={o.optionKey}
                        onChange={(e) => setOverrideForms({ ...overrideForms, [t.team_id]: { ...o, optionKey: e.target.value } })}
                      />
                    </div>
                    <div className="field" style={{ flex: '1 1 260px' }}>
                      <label className="field-label" htmlFor={`ovr-reason-${t.team_id}`}>Reason (required, audited)</label>
                      <input
                        id={`ovr-reason-${t.team_id}`}
                        className="input"
                        maxLength={400}
                        value={o.reason}
                        onChange={(e) => setOverrideForms({ ...overrideForms, [t.team_id]: { ...o, reason: e.target.value } })}
                        placeholder="e.g. TEC-104 reassignment after a dropout"
                      />
                    </div>
                    <ConfirmButton
                      label={busy === t.team_id ? 'Working' : 'Override lock'}
                      confirmLabel="Confirm override"
                      disabled={busy !== null || !elevated || !keyOk || !reasonOk}
                      onConfirm={() => void overrideLock(t, o.optionKey, o.reason)}
                      title={
                        !elevated
                          ? 'Requires identity confirmation above'
                          : !reasonOk
                            ? 'A reason of at least 4 characters is required'
                            : 'Replaces the team repository choice; the reason is audited'
                      }
                    />
                  </div>
                </div>
              )
            })}
          </div>
        )}
      </Panel>

      <Panel exhibit="EX-15" title="Auto-submit scan">
        <p className="muted small">
          The worker scans each loop for level work that must be submitted automatically. This control enqueues the
          same scan immediately, which captures late progress without waiting for the next worker cycle. The trigger is
          written to the audit trail; the backend requires no step-up for it.
        </p>
        <ConfirmButton
          label={busy === 'auto-submit' ? 'Working' : 'Trigger auto-submit'}
          confirmLabel="Run scan now"
          disabled={busy !== null}
          onConfirm={() => void runAutoSubmit()}
        />
      </Panel>
    </div>
  )
}

/* ---------------- page ---------------- */

export default function AdminDashboard() {
  const { user } = useAuth()
  // Event context (F2): one shared selection drives the shell chip, this
  // picker and every event-scoped section. The provider owns the persisted
  // -> live -> first default, so there is no page-local pickDefaultEvent
  // effect; onCreated below still selects the just-created event (R4-M2).
  const { events, event: selected, eventId, selectCreatedEvent, setEventId, isLoading: eventsLoading, isError: eventsError } = useSelectedEvent()

  return (
    <div className="stack-lg">
      <header style={{ display: 'grid', gap: 8 }}>
        <span className="exhibit-num">OPERATIONS</span>
        <h1 className="display" style={{ margin: 0, fontSize: 'clamp(1.6rem, 4vw, 2.4rem)' }}>Organizer console</h1>
        {events.length > 0 && (
          <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', alignItems: 'center' }}>
            <div className="field" style={{ width: 320, maxWidth: '100%' }}>
              <label className="field-label" htmlFor="event-picker">Active event</label>
              <div className="select-wrap">
                <select id="event-picker" className="select" value={eventId} onChange={(e) => setEventId(e.target.value)}>
                  {events.map((e) => (
                    <option key={e.id} value={e.id}>{e.name} ({e.status})</option>
                  ))}
                </select>
              </div>
            </div>
            {selected && (
              <span className="muted small mono" style={{ alignSelf: 'flex-end' }}>
                {selected.id.slice(0, 8)} {'·'} <Link to="/admin/challenges">challenge tools</Link>
              </span>
            )}
          </div>
        )}
        {!eventsLoading && !eventsError && events.length === 0 && (
          <p className="muted small">No events exist yet. Create one below to unlock the rest of the console.</p>
        )}
      </header>

      <EventsSection selectedId={eventId} onCreated={selectCreatedEvent} />

      {eventId ? (
        <>
          <LiveOpsSection eventId={eventId} />
          <LevelOperationsSection eventId={eventId} role={user?.role ?? null} />
          <ReadinessSection eventId={eventId} />
          <ExportsSection eventId={eventId} />
        </>
      ) : !eventsLoading && !eventsError ? (
        <EmptyState title="Select or create an event" note="Live ops, readiness and exports operate on one event at a time." />
      ) : null}

      <AuditSection />
      <DisputesSection />
      <RescoreSection />
      <SystemHealthSection />
      <ReviewerWorkloadSection />
      <OperatorKillSwitchesSection role={user?.role ?? null} />
    </div>
  )
}
