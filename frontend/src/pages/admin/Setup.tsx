import { useEffect, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { api, ApiRequestError } from '../../lib/api'
import { useAuth } from '../../lib/auth'
import type { LiveOps } from '../../lib/types'
import {
  Button,
  Chip,
  EmptyState,
  ErrorBanner,
  Field,
  LoadingShell,
  Panel,
  StatusChip,
} from '../../ui/components'
import { adminErrorText, needsStepUp, StepUpGateHint, StepUpPanel, useStepUpWindow } from '../../components/StepUp'
import { useSelectedEvent } from '../../admin/SelectedEvent'
import { fmtDateTime } from '../../lib/format'

interface Team {
  id: string
  name: string
  member_count: number
}

interface Participant {
  id: string
  email: string
  name: string
  role: string
  team_id: string
  team_name: string
  password_set: boolean
  created_at: string
}

/** One page of the cursor-paginated roster endpoint (F-09). */
interface ParticipantPage {
  participants: Participant[]
  next_cursor: string | null
  total: number
}

interface ConfigRevision {
  version: number
  config: Record<string, unknown>
  rule_set_hash: string
  reason: string
  created_at: string
  frozen_at: string | null
}

const EMPTY_STAGES: LiveOps['stages'] = []
const EMPTY_TEAMS: Team[] = []
const EMPTY_PARTICIPANTS: Participant[] = []

const TIME_REASONS = ['ACCOMMODATION', 'OUTAGE', 'DEVICE_FAILURE', 'OTHER'] as const

// The roster endpoint caps every page at 500 rows (F-09); follow the cursor
// chain instead of a single unpaginated request, with a safety bound so a
// pathological roster cannot loop forever. The dropdown lists the full roster
// up to this bound and says so when it stops early.
const PARTICIPANT_PAGE_LIMIT = 500
const PARTICIPANT_MAX_PAGES = 40

export default function AdminSetup() {
  const { user } = useAuth()
  const queryClient = useQueryClient()
  const isAdmin = user?.role === 'admin'
  // The selected event comes from the shared context (F2) so this page's
  // selector, the shell header chip and the sidebar picker write one persisted
  // choice; every query below then works on the event the organizer actually
  // picked instead of a page-local first-event default.
  const { events, event, eventId, setEventId, isLoading: eventsLoading, isError: eventsError } = useSelectedEvent()
  const [stageId, setStageId] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [stepUpUntil, setStepUpUntil] = useState<number | null>(null)
  const [newTeamJoinCode, setNewTeamJoinCode] = useState<string | null>(null)
  const [showTeamJoinCode, setShowTeamJoinCode] = useState(false)
  const { nowMs, elevated } = useStepUpWindow(stepUpUntil)

  const liveQ = useQuery({
    queryKey: ['admin-live', eventId],
    queryFn: () => api<LiveOps>(`/v1/admin/events/${eventId}/live`),
    enabled: !!eventId,
  })
  const teamsQ = useQuery({
    queryKey: ['admin-teams', eventId],
    queryFn: () => api<{ teams: Team[] }>(`/v1/admin/events/${eventId}/teams`),
    enabled: !!eventId,
  })
  // F-09: the roster endpoint is cursor-paginated with a hard 500-row page
  // cap; a single unpaginated request silently truncated the selector beyond
  // the first page. Follow the cursor chain (distinct query key so this full
  // fetch never fights the Participants page's paged cache).
  const participantsQ = useQuery({
    queryKey: ['admin-participants-full', eventId],
    queryFn: async (): Promise<{ participants: Participant[]; total: number; truncated: boolean }> => {
      const rows: Participant[] = []
      let cursor: string | null = null
      let total = 0
      for (let page = 0; page < PARTICIPANT_MAX_PAGES; page += 1) {
        const params = new URLSearchParams({ limit: String(PARTICIPANT_PAGE_LIMIT) })
        if (cursor) params.set('cursor', cursor)
        const data = await api<ParticipantPage>(`/v1/admin/events/${eventId}/participants?${params.toString()}`)
        rows.push(...data.participants)
        total = data.total
        cursor = data.next_cursor
        if (!cursor) break
      }
      return { participants: rows, total, truncated: cursor !== null }
    },
    enabled: !!eventId,
  })
  const configQ = useQuery({
    queryKey: ['admin-config-revisions', eventId],
    queryFn: () => api<{
      config_version: number
      current_config: Record<string, unknown>
      revisions: ConfigRevision[]
    }>(`/v1/admin/events/${eventId}/config/revisions`),
    enabled: !!eventId,
  })

  const stages = liveQ.data?.stages ?? EMPTY_STAGES
  const teams = teamsQ.data?.teams ?? EMPTY_TEAMS
  const participants = participantsQ.data?.participants ?? EMPTY_PARTICIPANTS

  const [stageForm, setStageForm] = useState({ name: '', kind: 'main', grace: '3' })
  const [teamName, setTeamName] = useState('')
  const [configText, setConfigText] = useState('')
  const [configDirty, setConfigDirty] = useState(false)
  const [configReason, setConfigReason] = useState('')
  const [freezeConfig, setFreezeConfig] = useState(false)
  const [timeForm, setTimeForm] = useState({ delta: '300', reason: 'OUTAGE', reason_text: '', user_id: '' })
  const [scoreForm, setScoreForm] = useState({ team_id: '', points: '', reason: '', confirmed: false })

  useEffect(() => {
    if (!stageId || !stages.some((stage) => stage.id === stageId)) {
      setStageId(stages[0]?.id ?? '')
    }
  }, [stages, stageId])

  useEffect(() => {
    if (!configDirty && configQ.data) setConfigText(JSON.stringify(configQ.data.current_config ?? {}, null, 2))
  }, [configQ.data, configDirty])

  useEffect(() => {
    setStageForm({ name: '', kind: 'main', grace: '3' })
    setTeamName('')
    setConfigDirty(false)
    setConfigReason('')
    setFreezeConfig(false)
    setTimeForm({ delta: '300', reason: 'OUTAGE', reason_text: '', user_id: '' })
    setScoreForm({ team_id: '', points: '', reason: '', confirmed: false })
    setNewTeamJoinCode(null)
    setShowTeamJoinCode(false)
    setNotice(null)
    setError(null)
  }, [eventId])

  function clearMessages() {
    setError(null)
    setNotice(null)
  }

  function showError(err: unknown) {
    if (needsStepUp(err)) setStepUpUntil(null)
    setError(err instanceof ApiRequestError ? adminErrorText(err) : err instanceof Error ? err.message : 'The operation failed.')
  }

  async function createStage(e: React.FormEvent) {
    e.preventDefault()
    if (!eventId) return
    setBusy(true)
    clearMessages()
    try {
      await api(`/v1/admin/events/${eventId}/stages`, {
        method: 'POST',
        body: {
          name: stageForm.name.trim(),
          kind: stageForm.kind,
          grace_seconds: Number(stageForm.grace),
          config: {},
        },
      })
      setStageForm({ name: '', kind: 'main', grace: '3' })
      setNotice('Stage created.')
      await queryClient.invalidateQueries({ queryKey: ['admin-live', eventId] })
    } catch (err) {
      showError(err)
    } finally {
      setBusy(false)
    }
  }

  async function createTeam(e: React.FormEvent) {
    e.preventDefault()
    if (!isAdmin || !elevated || !eventId) return
    setBusy(true)
    clearMessages()
    try {
      const result = await api<{ team_id: string; join_code: string }>(`/v1/admin/events/${eventId}/teams`, {
        method: 'POST',
        body: { name: teamName.trim() },
      })
      setTeamName('')
      setNewTeamJoinCode(result.join_code)
      setShowTeamJoinCode(false)
      setNotice('Team created. Reveal the join code only when you are ready to share it privately.')
      await queryClient.invalidateQueries({ queryKey: ['admin-teams', eventId] })
      await queryClient.invalidateQueries({ queryKey: ['admin-live', eventId] })
    } catch (err) {
      showError(err)
    } finally {
      setBusy(false)
    }
  }

  async function saveConfig(e: React.FormEvent) {
    e.preventDefault()
    if (!eventId) return
    setBusy(true)
    clearMessages()
    try {
      const parsed: unknown = JSON.parse(configText)
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
        throw new Error('Configuration must be a JSON object.')
      }
      await api(`/v1/admin/events/${eventId}/config`, {
        method: 'POST',
        body: { config: parsed, reason: configReason.trim(), freeze: freezeConfig },
      })
      setNotice('Configuration revision saved.')
      setConfigDirty(false)
      await queryClient.invalidateQueries({ queryKey: ['admin-config-revisions', eventId] })
      await queryClient.invalidateQueries({ queryKey: ['admin-events'] })
    } catch (err) {
      showError(err)
    } finally {
      setBusy(false)
    }
  }

  async function adjustTime(e: React.FormEvent) {
    e.preventDefault()
    // The endpoint requires step-up verification for every staff role, so the
    // submit stays gated on the elevation window opened by the panel above
    // (F-02: organizers previously had no way to elevate on this page).
    if (!eventId || !stageId || !elevated) return
    setBusy(true)
    clearMessages()
    try {
      await api(`/v1/admin/events/${eventId}/time-adjustment`, {
        method: 'POST',
        body: {
          stage_id: stageId,
          delta_seconds: Number(timeForm.delta),
          reason_code: timeForm.reason,
          // F-02: the backend model requires a free-text audit reason
          // (3..500 chars) that this form never sent.
          reason: timeForm.reason_text.trim(),
          user_id: timeForm.user_id || null,
        },
      })
      setNotice('Time adjustment recorded.')
      setTimeForm((old) => ({ ...old, user_id: '' }))
    } catch (err) {
      showError(err)
    } finally {
      setBusy(false)
    }
  }

  async function bootstrapLevels() {
    if (!eventId) return
    setBusy(true)
    clearMessages()
    try {
      const result = await api<{ ok: boolean; created: number }>(`/v1/admin/events/${eventId}/levels/bootstrap`, {
        method: 'POST',
      })
      setNotice(
        result.created > 0
          ? `Created ${result.created} missing level stage${result.created === 1 ? '' : 's'} (Level 1 to 4 flow).`
          : 'All four level stages already exist.',
      )
      await queryClient.invalidateQueries({ queryKey: ['admin-live', eventId] })
    } catch (err) {
      showError(err)
    } finally {
      setBusy(false)
    }
  }

  async function adjustScore(e: React.FormEvent) {
    e.preventDefault()
    if (!isAdmin || !elevated || !stageId || !scoreForm.team_id || !scoreForm.reason.trim() || !scoreForm.confirmed) return
    setBusy(true)
    clearMessages()
    try {
      await api('/v1/admin/adjustments', {
        method: 'POST',
        body: {
          stage_id: stageId,
          team_id: scoreForm.team_id,
          points: Number(scoreForm.points),
          reason: scoreForm.reason.trim(),
        },
      })
      setNotice('Manual score adjustment appended to the score ledger.')
      setScoreForm({ team_id: '', points: '', reason: '', confirmed: false })
    } catch (err) {
      showError(err)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="stack-lg">
      <header className="stack">
        <span className="exhibit-num">EVENT CONFIGURATION</span>
        <h1 className="display" style={{ margin: 0, fontSize: 'clamp(1.6rem, 4vw, 2.4rem)' }}>Setup &amp; scoring</h1>
        <p className="muted small" style={{ maxWidth: '80ch' }}>
          Create stages and teams, manage event configuration revisions, adjust stage time and append audited score adjustments.
        </p>
        <div className="field" style={{ width: 440, maxWidth: '100%' }}>
          <label className="field-label" htmlFor="setup-event">Event</label>
          <div className="select-wrap">
            <select id="setup-event" className="select" value={eventId} onChange={(e) => setEventId(e.target.value)}>
              <option value="">Select event</option>
              {events.map((event) => <option key={event.id} value={event.id}>{event.name} ({event.status})</option>)}
            </select>
          </div>
        </div>
        {event && <div className="small muted mono">{event.slug} · config v{event.config_version} · {event.timezone}</div>}
      </header>

      {eventsLoading && <LoadingShell label="Loading events" />}
      {error && <div className="banner banner-tone-danger" role="alert">{error}</div>}
      {notice && <div className="banner banner-tone-ok" role="status">{notice}</div>}
      {!eventId && !eventsLoading && !eventsError && <EmptyState title="Select an event" note="Create an event in Operations before setting up its stages and teams." />}

      {eventId && (
        <>
          <StepUpPanel
            stepUpUntil={stepUpUntil}
            onStepUp={setStepUpUntil}
            nowMs={nowMs}
            note="Time adjustments require a fresh password confirmation for every staff role; team creation and manual score adjustments additionally require admin access."
          />

          <div className="grid-2">
            <Panel
              exhibit="01"
              title="Create stage"
              actions={(
                <Button
                  size="sm"
                  disabled={busy}
                  onClick={() => void bootstrapLevels()}
                  title="Creates the four level stages (Level 1 to 4) if they are missing"
                >
                  Bootstrap 4-level flow
                </Button>
              )}
            >
              <form onSubmit={createStage} className="stack" style={{ gap: 12 }}>
                <Field label="Stage name" htmlFor="stage-name" required>
                  <input id="stage-name" className="input" minLength={2} maxLength={120} required value={stageForm.name} onChange={(e) => setStageForm({ ...stageForm, name: e.target.value })} />
                </Field>
                <div className="grid-2">
                  <Field label="Stage kind" htmlFor="stage-kind" required hint="Only main stages can be created here; the four level stages come from the bootstrap flow.">
                    <select id="stage-kind" className="select" value={stageForm.kind} onChange={(e) => setStageForm({ ...stageForm, kind: e.target.value })}>
                      {/* F-04: the backend rejects every kind except main here
                          ("Only main stages can be created here; use level
                          bootstrap."), so only main is offered. */}
                      <option value="main">main</option>
                    </select>
                  </Field>
                  <Field label="Grace seconds" htmlFor="stage-grace">
                    <input id="stage-grace" className="input mono-input" type="number" min={0} max={3600} value={stageForm.grace} onChange={(e) => setStageForm({ ...stageForm, grace: e.target.value })} />
                  </Field>
                </div>
                <Button type="submit" variant="primary" disabled={busy || stageForm.name.trim().length < 2}>Create stage</Button>
              </form>
              <div className="ruled" style={{ marginTop: 14 }}>
                {liveQ.isLoading && <LoadingShell label="Loading stages" />}
                {liveQ.isError && <ErrorBanner error={liveQ.error} onRetry={() => void liveQ.refetch()} />}
                {stages.map((stage) => (
                  <div className="kv-row" key={stage.id}>
                    <span>{stage.name}</span><StatusChip value={stage.status} />
                  </div>
                ))}
                {liveQ.data && stages.length === 0 && <p className="muted small">No stages exist yet.</p>}
              </div>
            </Panel>

            <Panel exhibit="02" title="Create team">
              {isAdmin ? (
                <form onSubmit={createTeam} className="stack" style={{ gap: 12 }}>
                  <Field label="Team name" htmlFor="team-name" required>
                    <input id="team-name" className="input" minLength={2} maxLength={120} required value={teamName} onChange={(e) => setTeamName(e.target.value)} disabled={!elevated} />
                  </Field>
                  <Button type="submit" variant="primary" disabled={busy || !elevated || teamName.trim().length < 2}>Create team</Button>
                  {!elevated && <p className="muted small">Confirm your admin password above to create a team.</p>}
                </form>
              ) : (
                <p className="muted small">Only administrators can create teams. Organizers can view the team roster.</p>
              )}
              {newTeamJoinCode && (
                <div className="banner banner-tone-warn" style={{ marginTop: 12 }}>
                  <div className="banner-title">New team join code</div>
                  <p className="small">This code is hidden by default so it is not left visible on the operations screen.</p>
                  <Button size="sm" onClick={() => setShowTeamJoinCode((shown) => !shown)}>
                    {showTeamJoinCode ? 'Hide join code' : 'Reveal join code'}
                  </Button>
                  {showTeamJoinCode && <code className="mono">{newTeamJoinCode}</code>}
                </div>
              )}
              <div className="ruled" style={{ marginTop: 14 }}>
                {teamsQ.isLoading && <LoadingShell label="Loading teams" />}
                {teamsQ.isError && <ErrorBanner error={teamsQ.error} onRetry={() => void teamsQ.refetch()} />}
                {teams.map((team) => <div className="kv-row" key={team.id}><span>{team.name}</span><Chip>{team.member_count} members</Chip></div>)}
                {teamsQ.data && teams.length === 0 && <p className="muted small">No teams created.</p>}
              </div>
            </Panel>
          </div>

          <Panel exhibit="03" title="Event configuration revisions">
            {configQ.isLoading && <LoadingShell label="Loading configuration" />}
            {configQ.isError && <ErrorBanner error={configQ.error} onRetry={() => void configQ.refetch()} />}
            {configQ.data && (
              <>
                <div className="small muted">Current configuration version: <strong>{configQ.data.config_version}</strong></div>
                <form onSubmit={saveConfig} className="stack" style={{ gap: 12, marginTop: 12 }}>
                  <Field label="Configuration JSON" htmlFor="event-config" required>
                    {/* Follow-up (REM-039): the backend config revision endpoint (ConfigIn)
                        accepts an arbitrary JSON dict with no explicit timezone field;
                        the event-level timezone lives on EventIn and is shown in the
                        header above. When the lib agent exposes timezone in the event
                        config payload, thread it through here instead of editing raw JSON. */}
                    <textarea id="event-config" className="textarea mono-input" rows={12} spellCheck={false} required value={configText} onChange={(e) => { setConfigText(e.target.value); setConfigDirty(true) }} />
                  </Field>
                  <Field label="Revision reason" htmlFor="config-reason" required>
                    <input id="config-reason" className="input" minLength={5} maxLength={500} required value={configReason} onChange={(e) => setConfigReason(e.target.value)} />
                  </Field>
                  <label className="small" style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                    <input type="checkbox" checked={freezeConfig} onChange={(e) => setFreezeConfig(e.target.checked)} />
                    Freeze this revision into the active event configuration
                  </label>
                  <Button type="submit" variant="primary" disabled={busy || !configDirty || configReason.trim().length < 5}>Save revision</Button>
                </form>
                <div className="ruled" style={{ marginTop: 18 }}>
                  <div className="overline" style={{ padding: '10px 0' }}>History</div>
                  {configQ.data.revisions.length === 0 && <p className="muted small">No revisions yet.</p>}
                  {configQ.data.revisions.map((revision) => (
                    <div className="kv-row" key={revision.version} style={{ alignItems: 'flex-start' }}>
                      <div>
                        <strong>v{revision.version}</strong> {revision.frozen_at && <Chip tone="ok">frozen</Chip>}
                        <div className="muted small">{revision.reason}</div>
                        <div className="mono small muted">{revision.rule_set_hash}</div>
                      </div>
                      <div className="stack" style={{ alignItems: 'flex-end', gap: 6 }}>
                        <span className="muted small">{fmtDateTime(revision.created_at)}</span>
                        <Button size="sm" onClick={() => { setConfigText(JSON.stringify(revision.config, null, 2)); setConfigReason(`New revision based on v${revision.version}`); setFreezeConfig(false); setConfigDirty(true) }}>Load into editor</Button>
                      </div>
                    </div>
                  ))}
                </div>
              </>
            )}
          </Panel>

          <Panel exhibit="04" title="Time adjustment">
            <form onSubmit={adjustTime} className="stack" style={{ gap: 12 }}>
              <div className="grid-2">
                <Field label="Stage" htmlFor="time-stage" required>
                  <select id="time-stage" className="select" value={stageId} onChange={(e) => setStageId(e.target.value)} required>
                    <option value="">Select stage</option>
                    {stages.map((stage) => <option key={stage.id} value={stage.id}>{stage.name} ({stage.status})</option>)}
                  </select>
                </Field>
                <Field label="Time delta (seconds)" htmlFor="time-delta" required
                  hint="The server accepts ±3600 seconds per adjustment.">
                  {/* F-02: the input advertised ±86400 while the server caps
                      the absolute delta at 3600 seconds; keep the bounds in
                      step with the documented per-action ceiling. */}
                  <input id="time-delta" className="input mono-input" type="number" min={-3600} max={3600} step={1} required value={timeForm.delta} onChange={(e) => setTimeForm({ ...timeForm, delta: e.target.value })} />
                </Field>
                <Field label="Reason code" htmlFor="time-reason" required>
                  <select id="time-reason" className="select" value={timeForm.reason} onChange={(e) => setTimeForm({ ...timeForm, reason: e.target.value })}>
                    {TIME_REASONS.map((reason) => <option key={reason}>{reason}</option>)}
                  </select>
                </Field>
                <Field label="Reason (audit trail)" htmlFor="time-reason-text" required>
                  {/* F-02: the backend model requires a free-text reason; the
                      code dropdown alone made every submission a 422. */}
                  <input id="time-reason-text" className="input" minLength={3} maxLength={500} required value={timeForm.reason_text} onChange={(e) => setTimeForm({ ...timeForm, reason_text: e.target.value })} />
                </Field>
                <Field label="Participant (optional)" htmlFor="time-participant">
                  <select id="time-participant" className="select" value={timeForm.user_id} onChange={(e) => setTimeForm({ ...timeForm, user_id: e.target.value })}>
                    <option value="">Whole stage</option>
                    {participants.map((participant) => <option key={participant.id} value={participant.id}>{participant.email}</option>)}
                  </select>
                </Field>
              </div>
              {participantsQ.data?.truncated && (
                <p className="muted small" role="note">
                  Roster larger than {PARTICIPANT_MAX_PAGES * PARTICIPANT_PAGE_LIMIT} entries; only the first {participants.length} are listed in the selector above.
                </p>
              )}
              <Button type="submit" variant="primary" disabled={busy || !elevated || !stageId || Number(timeForm.delta) === 0 || timeForm.reason_text.trim().length < 3}>Record time adjustment</Button>
              {!elevated && <p className="muted small">Confirm your password above to record a time adjustment.</p>}
            </form>
          </Panel>

          {isAdmin && (
            <Panel exhibit="05" title="Manual score adjustment" actions={!elevated ? <StepUpGateHint /> : undefined}>
              <form onSubmit={adjustScore} className="stack" style={{ gap: 12 }}>
                <div className="grid-2">
                  <Field label="Stage" htmlFor="score-stage" required>
                    <select id="score-stage" className="select" value={stageId} onChange={(e) => setStageId(e.target.value)} required>
                      <option value="">Select stage</option>
                      {stages.map((stage) => <option key={stage.id} value={stage.id}>{stage.name}</option>)}
                    </select>
                  </Field>
                  <Field label="Team" htmlFor="score-team" required>
                    <select id="score-team" className="select" value={scoreForm.team_id} onChange={(e) => setScoreForm({ ...scoreForm, team_id: e.target.value })} required>
                      <option value="">Select team</option>
                      {teams.map((team) => <option key={team.id} value={team.id}>{team.name}</option>)}
                    </select>
                  </Field>
                  <Field label="Points (+/-)" htmlFor="score-points" required>
                    <input id="score-points" className="input mono-input" type="number" min={-10000} max={10000} step="0.01" required value={scoreForm.points} onChange={(e) => setScoreForm({ ...scoreForm, points: e.target.value })} />
                  </Field>
                  <Field label="Audit reason" htmlFor="score-reason" required>
                    <input id="score-reason" className="input" minLength={5} maxLength={1000} required value={scoreForm.reason} onChange={(e) => setScoreForm({ ...scoreForm, reason: e.target.value })} />
                  </Field>
                </div>
                <label className="small" style={{ display: 'flex', gap: 8, alignItems: 'flex-start' }}>
                  <input type="checkbox" checked={scoreForm.confirmed} onChange={(e) => setScoreForm({ ...scoreForm, confirmed: e.target.checked })} />
                  I understand this creates an append-only score-ledger entry.
                </label>
                <Button type="submit" variant="danger" disabled={busy || !elevated || !scoreForm.confirmed || !stageId || !scoreForm.team_id || !scoreForm.reason.trim() || !Number(scoreForm.points)}>
                  Append score adjustment
                </Button>
              </form>
            </Panel>
          )}
        </>
      )}
    </div>
  )
}
