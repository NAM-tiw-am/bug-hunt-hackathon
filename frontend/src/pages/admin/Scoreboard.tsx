import { useEffect, useMemo, useState } from 'react'
import { useInfiniteQuery, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, ApiRequestError } from '../../lib/api'
import type { AdminEvent, LeaderboardResponse, LeaderboardRow, LiveOps } from '../../lib/types'
import { fmtDateTime, fmtPoints } from '../../lib/format'
import { Panel, Button, Field, Chip, EmptyState, ErrorBanner, LoadingShell } from '../../ui/components'
import { Modal, ConfirmDialog, Pagination, useToast } from '../../admin/ui'
import { useAuth } from '../../lib/auth'
import { adminErrorText, needsStepUp, StepUpGateHint, StepUpPanel, useStepUpWindow } from '../../components/StepUp'

interface AdminTeam {
  id: string
  name: string
  member_count: number
}

interface LedgerEntry {
  id: string
  stage_id: string
  team_id: string
  team_name: string
  submission_id: string | null
  component: string
  kind: string
  points: number
  reason_code: string
  category: string | null
  note: string | null
  incident_id: string | null
  actor_id: string | null
  created_at: string
}

const LEDGER_KINDS = ['award', 'bonus', 'penalty', 'adjustment', 'reversal'] as const

export default function Scoreboard() {
  const { user } = useAuth()
  const queryClient = useQueryClient()
  const isAdmin = user?.role === 'admin'

  const eventsQ = useQuery({
    queryKey: ['admin-events'],
    queryFn: () => api<{ events: AdminEvent[] }>('/v1/admin/events'),
  })
  const [eventId, setEventId] = useState('')
  const [stageId, setStageId] = useState('')
  const [tab, setTab] = useState<'board' | 'history'>('board')
  const [adjustOpen, setAdjustOpen] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [stepUpUntil, setStepUpUntil] = useState<number | null>(null)
  const { nowMs, elevated } = useStepUpWindow(stepUpUntil)

  const liveQ = useQuery({
    queryKey: ['admin-live', eventId],
    queryFn: () => api<LiveOps>(`/v1/admin/events/${eventId}/live`),
    enabled: !!eventId,
  })
  const stages = liveQ.data?.stages ?? []

  const boardQ = useQuery({
    queryKey: ['admin-leaderboard', stageId],
    queryFn: () => api<LeaderboardResponse>(`/v1/leaderboard/${stageId}`),
    enabled: !!stageId,
    refetchInterval: 15_000,
  })
  const rows = boardQ.data?.snapshot?.rows ?? []

  useEffect(() => {
    if (!eventId && eventsQ.data?.events.length) setEventId(eventsQ.data.events[0].id)
  }, [eventsQ.data, eventId])

  useEffect(() => {
    if (!stageId || !stages.some((s) => s.id === stageId)) setStageId(stages[0]?.id ?? '')
  }, [stages, stageId])

  useEffect(() => {
    setStageId('')
    setError(null)
  }, [eventId])

  async function applyAdjustment(input: { stage_id: string; team_id: string; points: number; reason: string }) {
    setError(null)
    try {
      await api<{ ok: boolean }>('/v1/admin/adjustments', { method: 'POST', body: input })
      await queryClient.invalidateQueries({ queryKey: ['admin-leaderboard', stageId] })
      await queryClient.invalidateQueries({ queryKey: ['admin-event-ledger', eventId] })
    } catch (err) {
      if (needsStepUp(err)) setStepUpUntil(null)
      throw err instanceof ApiRequestError ? err : new ApiRequestError({ code: 'OPERATION', serverMessage: 'The adjustment failed.' })
    }
  }

  return (
    <div className="stack-lg">
      <div className="admin-page-head">
        <div>
          <span className="exhibit-num">SCORING</span>
          <h1 className="display admin-page-title">Scoreboard</h1>
          <p className="muted small" style={{ marginTop: 6 }}>
            Server-computed standings from the published leaderboard snapshot. Scores are authoritative server-side;
            manual adjustments append to the score ledger and are audited.
          </p>
        </div>
        <span style={{ display: 'inline-flex', gap: 10, alignItems: 'center' }}>
          {isAdmin && !elevated && <StepUpGateHint />}
          <Button variant="primary" disabled={!isAdmin} onClick={() => setAdjustOpen(true)}>
            Adjust team score
          </Button>
        </span>
      </div>

      {isAdmin && (
        <StepUpPanel
          stepUpUntil={stepUpUntil}
          onStepUp={setStepUpUntil}
          nowMs={nowMs}
          note="Manual score adjustments require admin access and a fresh password confirmation, valid for five minutes."
        />
      )}
      {!isAdmin && <p className="muted small">Adjustments are admin-only. Organizers can read the board and the ledger history.</p>}
      {error && <ErrorBanner error={new ApiRequestError({ code: 'OPERATION', serverMessage: error })} />}

      <div className="field" style={{ width: 440, maxWidth: '100%' }}>
        <label className="field-label" htmlFor="sb-event">Event</label>
        <div className="select-wrap">
          <select id="sb-event" className="select" value={eventId} onChange={(e) => setEventId(e.target.value)}>
            <option value="">Select event</option>
            {(eventsQ.data?.events ?? []).map((e) => <option key={e.id} value={e.id}>{e.name} ({e.status})</option>)}
          </select>
        </div>
      </div>
      <div className="field" style={{ width: 440, maxWidth: '100%' }}>
        <label className="field-label" htmlFor="sb-stage">Stage</label>
        <div className="select-wrap">
          <select id="sb-stage" className="select" value={stageId} onChange={(e) => setStageId(e.target.value)}>
            <option value="">Select stage</option>
            {stages.map((s) => <option key={s.id} value={s.id}>{s.name} ({s.status})</option>)}
          </select>
        </div>
      </div>

      <div className="tabs" role="tablist">
        <button role="tab" aria-selected={tab === 'board'} className={`tab ${tab === 'board' ? 'active' : ''}`} onClick={() => setTab('board')}>Live rankings</button>
        <button role="tab" aria-selected={tab === 'history'} className={`tab ${tab === 'history' ? 'active' : ''}`} onClick={() => setTab('history')}>Adjustment history</button>
      </div>

      {tab === 'board' && (
        <Panel title="Team rankings" actions={<Chip tone="signal" size="lg">auto-refresh 15s</Chip>}>
          {!stageId && eventId && <EmptyState title="No stages configured" note="Create a stage under Setup, then publish results to see standings." />}
          {stageId && boardQ.isLoading && <LoadingShell label="Loading leaderboard" />}
          {stageId && boardQ.isError && <ErrorBanner error={boardQ.error} onRetry={() => void boardQ.refetch()} />}
          {stageId && boardQ.data && !boardQ.data.visible && (
            <EmptyState title="Leaderboard hidden" note={boardQ.data.message ?? 'Results have not been released for this stage yet.'} />
          )}
          {stageId && boardQ.data?.visible && !boardQ.data.snapshot && (
            <EmptyState title="No results published yet" note={boardQ.data.message ?? 'The standings appear once a snapshot is published for this stage.'} />
          )}
          {stageId && boardQ.data?.snapshot && rows.length === 0 && (
            <EmptyState title="Snapshot has no rows" note={`Generated ${boardQ.data.snapshot.generated_at ? fmtDateTime(boardQ.data.snapshot.generated_at) : ''}. No team scored yet.`} />
          )}
          {stageId && rows.length > 0 && (
            <div className="table-scroll">
              <table className="table">
                <caption className="sr-only">Team rankings from the published snapshot</caption>
                <thead><tr><th scope="col" className="num">Rank</th><th scope="col">Team</th><th scope="col" className="num">Score</th><th scope="col" className="num">Invalid reports</th><th scope="col">Last accepted</th></tr></thead>
                <tbody>
                  {rows.map((r: LeaderboardRow) => (
                    <tr key={r.team_id}>
                      <td className="num mono" style={{ fontWeight: 600 }}>{r.rank}</td>
                      <td style={{ fontWeight: 600 }}>{r.team_name}</td>
                      <td className="num mono" style={{ fontSize: 16, fontWeight: 600, color: 'var(--paper)' }}>{fmtPoints(r.score)}</td>
                      <td className="num mono" style={{ color: r.invalid_reports > 0 ? 'var(--warn)' : 'var(--muted)' }}>{r.invalid_reports}</td>
                      <td className="mono small">{r.last_accepted_at ? fmtDateTime(r.last_accepted_at) : '-'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {boardQ.data?.snapshot && (
            <p className="muted small" style={{ marginTop: 10 }}>
              Snapshot generated {fmtDateTime(boardQ.data.snapshot.generated_at)}. The server recomputes totals from the
              append-only score ledger; this console never adjusts scores in place.
            </p>
          )}
        </Panel>
      )}

      {tab === 'history' && eventId && <LedgerHistory eventId={eventId} />}

      {adjustOpen && eventId && (
        <AdjustScoreModal
          eventId={eventId}
          stageId={stageId}
          stages={stages}
          elevated={elevated}
          onApplied={() => setAdjustOpen(false)}
          onClose={() => setAdjustOpen(false)}
          onApply={applyAdjustment}
        />
      )}
    </div>
  )
}

function AdjustScoreModal({
  eventId,
  stageId,
  stages,
  elevated,
  onApplied,
  onClose,
  onApply,
}: {
  eventId: string
  stageId: string
  stages: LiveOps['stages']
  elevated: boolean
  onApplied: () => void
  onClose: () => void
  onApply: (input: { stage_id: string; team_id: string; points: number; reason: string }) => Promise<void>
}) {
  const toast = useToast()
  const [form, setForm] = useState({ stage_id: stageId, team_id: '', points: '', reason: '' })
  const [confirming, setConfirming] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const teamsQ = useQuery({
    queryKey: ['admin-teams', eventId],
    queryFn: () => api<{ teams: AdminTeam[] }>(`/v1/admin/events/${eventId}/teams`),
  })

  const amt = Number(form.points)
  const team = (teamsQ.data?.teams ?? []).find((t) => t.id === form.team_id)
  const valid =
    !!form.stage_id &&
    !!team &&
    form.points.trim() !== '' &&
    !Number.isNaN(amt) &&
    amt !== 0 &&
    Math.abs(amt) <= 10000 &&
    form.reason.trim().length >= 3 &&
    form.reason.trim().length <= 1000

  async function apply() {
    if (!valid) return
    setBusy(true)
    setError(null)
    try {
      await onApply({ stage_id: form.stage_id, team_id: form.team_id, points: amt, reason: form.reason.trim() })
      toast.push({ kind: 'warning', title: 'Score adjusted', body: `${team?.name ?? 'team'}: ${amt >= 0 ? '+' : ''}${amt}` })
      setConfirming(false)
      onApplied()
    } catch (err) {
      setError(adminErrorText(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal title="Manual score adjustment" onClose={onClose} wide actions={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" disabled={!valid || !elevated || busy} onClick={() => setConfirming(true)}>Review change</Button></>}>
      <p className="muted small" style={{ marginTop: 0 }}>
        Appends an adjustment entry to the append-only score ledger for the chosen stage and team. The board reflects it
        after the next snapshot refresh.
      </p>
      <div className="stack" style={{ gap: 12 }}>
        {!elevated && <div className="banner banner-tone-warn"><div className="small">Confirm your identity in the step-up panel above to enable the adjustment.</div></div>}
        {error && <div className="field-error" role="alert">{error}</div>}
        <div className="grid-split">
          <Field label="Stage" htmlFor="adj-stage" required hint="The ledger entry is attached to this stage.">
            <div className="select-wrap"><select id="adj-stage" className="select" value={form.stage_id} onChange={(e) => setForm({ ...form, stage_id: e.target.value })}><option value="">Select stage</option>{stages.map((s) => <option key={s.id} value={s.id}>{s.name} ({s.status})</option>)}</select></div>
          </Field>
          <Field label="Team" htmlFor="adj-team" required>
            <div className="select-wrap"><select id="adj-team" className="select" value={form.team_id} onChange={(e) => setForm({ ...form, team_id: e.target.value })}><option value="">Select team</option>{(teamsQ.data?.teams ?? []).map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}</select></div>
          </Field>
        </div>
        <div className="grid-split">
          <Field label="Adjustment amount" htmlFor="adj-amount" required hint="Positive adds, negative subtracts. Non-zero, within +/-10000.">
            <input id="adj-amount" className="input mono" type="number" step="0.5" value={form.points} onChange={(e) => setForm({ ...form, points: e.target.value })} />
          </Field>
          <Field label="Audit reason" htmlFor="adj-reason" required hint={`${form.reason.trim().length}/1000 (3 to 1000 characters)`}>
            <textarea id="adj-reason" className="textarea" maxLength={1000} value={form.reason} onChange={(e) => setForm({ ...form, reason: e.target.value })} />
          </Field>
        </div>
        <div className="panel-2" style={{ padding: 12 }}>
          <div className="kv-row"><span className="kv-key">Action</span><span className="kv-val mono">POST /v1/admin/adjustments (audited as scoring.manual_adjustment)</span></div>
          <div className="kv-row"><span className="kv-key">Stage</span><span className="kv-val">{stages.find((s) => s.id === form.stage_id)?.name ?? 'not selected'}</span></div>
          <div className="kv-row"><span className="kv-key">Team</span><span className="kv-val">{team?.name ?? 'not selected'}</span></div>
        </div>
      </div>
      {confirming && valid && (
        <ConfirmDialog
          title="Confirm score adjustment"
          danger={amt < 0}
          confirmLabel="Apply adjustment"
          message={`Apply ${amt >= 0 ? '+' : ''}${amt} to ${team?.name}? This appends a permanent score-ledger entry and an audit record; it is never silently overwritten.`}
          onCancel={() => setConfirming(false)}
          onConfirm={() => void apply()}
        />
      )}
    </Modal>
  )
}

function LedgerHistory({ eventId }: { eventId: string }) {
  const teamsQ = useQuery({
    queryKey: ['admin-teams', eventId],
    queryFn: () => api<{ teams: AdminTeam[] }>(`/v1/admin/events/${eventId}/teams`),
  })
  const [teamFilter, setTeamFilter] = useState('')
  const [kindFilter, setKindFilter] = useState('')
  const pageSize = 50
  const q = useInfiniteQuery({
    queryKey: ['admin-event-ledger', eventId, teamFilter, kindFilter],
    queryFn: ({ pageParam }) =>
      api<{ entries: LedgerEntry[]; total: number; limit: number; offset: number }>(
        `/v1/admin/events/${eventId}/ledger?limit=${pageSize}&offset=${pageParam}` +
          (teamFilter ? `&team_id=${encodeURIComponent(teamFilter)}` : '') +
          (kindFilter ? `&kind=${encodeURIComponent(kindFilter)}` : ''),
      ),
    initialPageParam: 0,
    getNextPageParam: (lastPage) =>
      lastPage.offset + lastPage.entries.length < lastPage.total ? lastPage.offset + lastPage.entries.length : undefined,
    refetchInterval: 30_000,
  })
  const entries = useMemo(() => q.data?.pages.flatMap((p) => p.entries) ?? [], [q.data])
  const total = q.data?.pages[0]?.total ?? 0

  return (
    <Panel title="Score ledger (append-only)" actions={<Chip tone="muted">server read</Chip>}>
      <div className="admin-toolbar">
        <div className="select-wrap"><select className="select" aria-label="Filter by team" value={teamFilter} onChange={(e) => setTeamFilter(e.target.value)}><option value="">All teams</option>{(teamsQ.data?.teams ?? []).map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}</select></div>
        <div className="select-wrap"><select className="select" aria-label="Filter by entry kind" value={kindFilter} onChange={(e) => setKindFilter(e.target.value)}><option value="">All kinds</option>{LEDGER_KINDS.map((k) => <option key={k} value={k}>{k}</option>)}</select></div>
      </div>
      {q.isLoading && <LoadingShell label="Loading ledger" />}
      {q.isError && <ErrorBanner error={q.error} onRetry={() => void q.refetch()} />}
      {q.data && entries.length === 0 && (
        <EmptyState title="No ledger entries" note="Awards, bonuses, penalties and manual adjustments appear here once recorded." />
      )}
      {entries.length > 0 && (
        <div className="table-scroll">
          <table className="table">
            <caption className="sr-only">Score ledger entries, newest first, showing {entries.length} of {total}</caption>
            <thead><tr><th scope="col">Time</th><th scope="col">Team</th><th scope="col">Kind</th><th scope="col" className="num">Points</th><th scope="col">Reason</th><th scope="col">Component</th><th scope="col">Incident</th></tr></thead>
            <tbody>
              {entries.map((e) => (
                <tr key={e.id}>
                  <td className="mono small">{fmtDateTime(e.created_at)}</td>
                  <td className="small">{e.team_name}</td>
                  <td><Chip tone={e.kind === 'penalty' ? 'danger' : e.kind === 'adjustment' ? 'warn' : 'muted'}>{e.kind}</Chip></td>
                  <td className="num mono" style={{ color: e.points < 0 ? 'var(--danger)' : 'var(--ok)' }}>{e.points >= 0 ? '+' : ''}{fmtPoints(e.points)}</td>
                  <td className="small">{e.note ?? e.reason_code}</td>
                  <td className="mono small">{e.component}</td>
                  <td className="mono small">{e.incident_id ? e.incident_id.slice(0, 8) : '-'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <Pagination page={1} pageSize={pageSize} total={total} onPage={() => undefined} />
      {q.hasNextPage && (
        <div style={{ marginTop: 10 }}>
          <Button size="sm" disabled={q.isFetchingNextPage} onClick={() => void q.fetchNextPage()}>
            {q.isFetchingNextPage ? 'Loading' : `Load more (${entries.length} of ${total})`}
          </Button>
        </div>
      )}
    </Panel>
  )
}
