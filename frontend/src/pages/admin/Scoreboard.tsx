// Scoreboard: the live published standings plus the two event-day score
// operations from backend/app/routers/admin.py:
//
//   POST /v1/admin/adjustments              admin + step-up (admin_step_up_verified)
//                                           body {stage_id, team_id, points, reason 3..1000}
//                                           nonzero, |points| <= 10000; appends an
//                                           immutable MANUAL ledger entry.
//   POST /v1/admin/submissions/{id}/rescore organizer | admin + step-up (step_up_verified)
//                                           body {reason 3..500}; 202; only terminal
//                                           bug_report submissions on unpublished stages.
//
// Standings come from the real leaderboard snapshots (GET /v1/leaderboard/{stage_id},
// staff-readable) written by the publication path. The append-only ledger itself is
// exportable under live operations; the page keeps no score state of its own, and the
// only local-storage write it can trigger is the event id the shared SelectedEvent
// provider persists for the selection made below.

import { useEffect, useRef, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { api, ApiRequestError } from '../../lib/api'
import { useAuth } from '../../lib/auth'
import type {
  AdjustmentResponse,
  AdminTeam,
  LeaderboardResponse,
  LiveStage,
  LiveStageRow,
  RescoreResponse,
  Role,
} from '../../lib/types'
import { fmtDateTime, fmtPoints } from '../../lib/format'
import {
  Chip,
  ConfirmButton,
  EmptyState,
  ErrorBanner,
  Field,
  LoadingShell,
  Panel,
  StatusChip,
} from '../../ui/components'
import { adminErrorText, needsStepUp, StepUpGateHint, StepUpPanel, useStepUpWindow } from '../../components/StepUp'
import { pointsInputValid } from '../../admin/helpers'
import { useSelectedEvent } from '../../admin/SelectedEvent'
import { LIVE_POLL_MS, useAdminLive } from '../../admin/useAdminLive'

const LIVE_STAGES: LiveStageRow[] = []

/* ---------- API helpers (exported for render tests) ---------- */

export function postManualAdjustment(input: {
  stage_id: string
  team_id: string
  points: number
  reason: string
}): Promise<AdjustmentResponse> {
  return api<AdjustmentResponse>('/v1/admin/adjustments', { method: 'POST', body: input })
}

export function postRescore(submissionId: string, reason: string): Promise<RescoreResponse> {
  return api<RescoreResponse>(`/v1/admin/submissions/${submissionId}/rescore`, {
    method: 'POST',
    body: { reason },
  })
}

/* ---------- page ---------- */

export default function AdminScoreboard() {
  const { user } = useAuth()
  // F2 (issue #106): the selection is shared, so this page scores exactly the
  // event the shell chip and the sidebar picker show. The provider owns the
  // events list query and R4-M2's default (persisted id, then the live event,
  // then the newest); a deliberate pick here is pinned and persisted there.
  const { events, eventId, setEventId, isLoading: eventsLoading } = useSelectedEvent()

  return (
    <div className="stack-lg">
      <div className="admin-page-head">
        <div>
          <span className="exhibit-num">SCORING</span>
          <h1 className="display admin-page-title">Scoreboard</h1>
          <p className="muted small" style={{ marginTop: 6, maxWidth: '72ch' }}>
            Published standings per stage from the server's leaderboard snapshots. Corrections append immutable ledger
            entries; scores are never silently overwritten and the board refreshes from the server.
          </p>
        </div>
      </div>

      <div className="field" style={{ width: 360, maxWidth: '100%' }}>
        <label className="field-label" htmlFor="scoreboard-event">Event</label>
        <div className="select-wrap">
          <select id="scoreboard-event" className="select" value={eventId} onChange={(e) => setEventId(e.target.value)}>
            <option value="">Select event</option>
            {events.map((e) => (
              <option key={e.id} value={e.id}>{e.name} ({e.status})</option>
            ))}
          </select>
        </div>
      </div>
      {eventsLoading && <LoadingShell label="Loading events" />}
      {!eventsLoading && events.length === 0 && (
        // The shared events query exposes no error state (the shell degrades
        // silently on a failed fetch too), so a failed fetch surfaces here as
        // the empty list instead of its own error banner.
        <EmptyState title="No events yet" note="Create an event under live operations before scoring." />
      )}

      {eventId && (
        <>
          <SnapshotSection eventId={eventId} />
          <AdjustmentSection eventId={eventId} role={user?.role ?? null} />
          <RescoreSection eventId={eventId} role={user?.role ?? null} />
        </>
      )}
    </div>
  )
}

/* ---------- published standings ---------- */

export function SnapshotSection({ eventId }: { eventId: string }) {
  // Round 3 follow-up (nit 9 class): shared observer hook - this page's two
  // sections previously declared the same cache key with different queryFn
  // casts and polling contracts.
  const liveQ = useAdminLive(eventId)
  const stages = liveQ.data?.stages ?? LIVE_STAGES
  const [stageId, setStageId] = useState('')
  // Derived default (no effect): the first stage stays selected until the
  // operator picks another, so the render is deterministic on the server and
  // during hydration.
  const selectedStageId = stages.some((s) => s.id === stageId) ? stageId : (stages[0]?.id ?? '')

  const boardQ = useQuery({
    queryKey: ['admin-leaderboard', selectedStageId],
    queryFn: () => api<LeaderboardResponse>(`/v1/leaderboard/${selectedStageId}`),
    refetchInterval: 15_000,
    enabled: !!selectedStageId,
  })

  const stage: LiveStage | undefined = stages.find((s) => s.id === selectedStageId)
  const snapshot = boardQ.data?.snapshot ?? null
  const rows = snapshot?.rows ?? []

  return (
    <Panel
      title="Published standings"
      actions={
        <span style={{ display: 'inline-flex', gap: 8, alignItems: 'center' }}>
          {boardQ.data?.version !== undefined && <Chip tone="muted">v{boardQ.data.version}</Chip>}
          <Chip tone="signal">{`auto-refresh ${LIVE_POLL_MS / 1000}s`}</Chip>
        </span>
      }
    >
      {liveQ.isLoading && <LoadingShell label="Loading stages" />}
      {liveQ.isError && <ErrorBanner error={liveQ.error} onRetry={() => void liveQ.refetch()} />}
      {liveQ.data && stages.length === 0 && (
        <EmptyState title="No stages" note="This event has no stages yet; standings follow stage publication." />
      )}
      {stages.length > 0 && (
        <>
          <div className="field" style={{ width: 360, maxWidth: '100%' }}>
            <label className="field-label" htmlFor="board-stage">Stage</label>
            <div className="select-wrap">
              <select
                id="board-stage"
                className="select"
                value={selectedStageId}
                onChange={(e) => setStageId(e.target.value)}
              >
                {stages.map((s) => (
                  <option key={s.id} value={s.id}>{s.name} ({s.status})</option>
                ))}
              </select>
            </div>
          </div>
          {stage && (
            <p className="muted small" style={{ marginTop: 0 }}>
              <StatusChip value={stage.status} />{' '}
              {stage.results_published_at
                ? `results published ${fmtDateTime(stage.results_published_at)}`
                : 'results not published yet; the snapshot appears when the stage is released'}
            </p>
          )}

          {boardQ.isError && <ErrorBanner error={boardQ.error} onRetry={() => void boardQ.refetch()} />}
          {boardQ.data && snapshot === null && (
            <EmptyState
              title="No results published yet"
              note={boardQ.data.message ?? 'The leaderboard snapshot appears once results are published for this stage.'}
            />
          )}
          {rows.length > 0 && (
            <div className="table-scroll">
              <table className="table">
                <caption className="sr-only">Team standings for the selected stage</caption>
                <thead>
                  <tr>
                    <th scope="col" className="num">Rank</th>
                    <th scope="col">Team</th>
                    <th scope="col" className="num">Score</th>
                    <th scope="col" className="num">Invalid reports</th>
                    <th scope="col">Last accepted</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((r) => (
                    <tr key={r.team_id}>
                      <td className="num mono" style={{ fontWeight: 600 }}>{r.rank}</td>
                      <td style={{ fontWeight: 600 }}>{r.team_name}</td>
                      <td className="num mono" style={{ fontSize: 16, fontWeight: 600 }}>{fmtPoints(r.score)}</td>
                      <td className="num mono">{r.invalid_reports}</td>
                      <td className="mono small">{r.last_accepted_at ? fmtDateTime(r.last_accepted_at) : '-'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {snapshot && (
            <p className="muted small" style={{ marginTop: 10 }}>
              Snapshot generated {fmtDateTime(snapshot.generated_at)}. Ranks follow the published tie-break: total score,
              then fewer invalid reports, then earlier last accepted finding.
            </p>
          )}
        </>
      )}
    </Panel>
  )
}

/* ---------- manual ledger adjustment (admin + step-up) ---------- */

export function AdjustmentSection({ eventId, role }: { eventId: string; role: Role | null }) {
  // Review fix (wave 4, cycle 2): the Overview quick action links here with
  // ?adjust=1; focus the form so the link lands somewhere real.
  const [searchParams] = useSearchParams()
  const adjustRef = useRef<HTMLDivElement | null>(null)
  const focusFromLink = searchParams.get('adjust') === '1'
  useEffect(() => {
    if (focusFromLink) adjustRef.current?.scrollIntoView({ behavior: 'smooth', block: 'center' })
  }, [focusFromLink])
  const queryClient = useQueryClient()
  const isAdmin = role === 'admin'
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [stepUpUntil, setStepUpUntil] = useState<number | null>(null)
  const { nowMs, elevated } = useStepUpWindow(stepUpUntil)

  const liveQ = useAdminLive(eventId)
  const teamsQ = useQuery({
    queryKey: ['admin-teams', eventId],
    queryFn: () => api<{ teams: AdminTeam[] }>(`/v1/admin/events/${eventId}/teams`),
  })

  const stages = liveQ.data?.stages ?? []
  const teams = teamsQ.data?.teams ?? []
  const [form, setForm] = useState({ stage_id: '', team_id: '', points: '', reason: '' })

  // Derived defaults (no effects): the first stage and team stay selected
  // until the operator picks others, keeping the render deterministic.
  const effectiveStageId = stages.some((s) => s.id === form.stage_id) ? form.stage_id : (stages[0]?.id ?? '')
  const effectiveTeamId = teams.some((t) => t.id === form.team_id) ? form.team_id : (teams[0]?.id ?? '')

  // ManualAdjustmentIn (backend): nonzero points, +/-10000, two decimals
  // (MAJ-6); the bounds are encoded here, not in the helper.
  const pointsOk = pointsInputValid(form.points, { min: -10000, max: 10000, requireNonZero: true })
  const pointsNum = Number(form.points)
  const reasonOk = form.reason.trim().length >= 3 && form.reason.trim().length <= 1000

  async function apply() {
    // PDF-MIN-13: elevation is re-checked inside the single code path; the
    // disabled ConfirmButton alone does not stop an Enter-key form submit.
    if (!elevated) {
      setError('Confirm your password in the step-up panel before appending a manual adjustment.')
      return
    }
    if (!pointsOk || !reasonOk || !effectiveStageId || !effectiveTeamId) return
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      const res = await postManualAdjustment({
        stage_id: effectiveStageId,
        team_id: effectiveTeamId,
        points: pointsNum,
        reason: form.reason.trim(),
      })
      setNotice(
        'Manual adjustment appended to the score ledger.' +
          (res.snapshot_refresh_queued
            ? ' A public snapshot refresh was queued; the standings above update once the worker completes it.'
            : ' The stage is not published, so no public snapshot refresh was needed.'),
      )
      setForm((f) => ({ ...f, points: '', reason: '' }))
      await queryClient.invalidateQueries({ queryKey: ['admin-leaderboard'] })
      await queryClient.invalidateQueries({ queryKey: ['admin-live', eventId] })
    } catch (err) {
      if (needsStepUp(err)) setStepUpUntil(null)
      setError(err instanceof ApiRequestError ? adminErrorText(err) : 'The adjustment failed.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div ref={adjustRef}>
    <Panel title="Manual score adjustment" actions={!elevated ? <StepUpGateHint /> : undefined}>
      <p className="muted small" style={{ marginTop: 0 }}>
        Appends an immutable ledger entry (reason code MANUAL) for one team on one stage. Nonzero, at most 10000 points
        in magnitude, two decimals. Every entry is audited with your identity.
      </p>
      {!isAdmin ? (
        <p className="muted small">
          Manual adjustments are administrator-only and require a fresh password confirmation. Organizers read the
          standings and the audit trail.
        </p>
      ) : (
        <>
          <StepUpPanel
            stepUpUntil={stepUpUntil}
            onStepUp={setStepUpUntil}
            nowMs={nowMs}
            note="Manual score adjustments append an append-only ledger entry and require a fresh password confirmation."
          />
          {error && <div className="banner banner-tone-danger" role="alert">{error}</div>}
          {notice && <div className="banner banner-tone-ok" role="status">{notice}</div>}
          <form
            onSubmit={(e) => { e.preventDefault(); void apply() }}
            className="stack panel-2"
            style={{ gap: 12, padding: 14 }}
            aria-label="Manual score adjustment"
          >
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 12 }}>
              <Field label="Stage" htmlFor="adj-stage" required>
                <div className="select-wrap">
                  <select
                    id="adj-stage"
                    className="select"
                    required
                    value={effectiveStageId}
                    onChange={(e) => setForm({ ...form, stage_id: e.target.value })}
                  >
                    <option value="">Select stage</option>
                    {stages.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
                  </select>
                </div>
              </Field>
              <Field label="Team" htmlFor="adj-team" required>
                <div className="select-wrap">
                  <select
                    id="adj-team"
                    className="select"
                    required
                    value={effectiveTeamId}
                    onChange={(e) => setForm({ ...form, team_id: e.target.value })}
                  >
                    <option value="">Select team</option>
                    {teams.map((t) => <option key={t.id} value={t.id}>{t.name} ({t.member_count} members)</option>)}
                  </select>
                </div>
              </Field>
              <Field label="Points (+/-)" htmlFor="adj-points" required hint="Positive adds, negative subtracts.">
                <input
                  id="adj-points"
                  className="input mono-input"
                  type="number"
                  step={0.01}
                  min={-10000}
                  max={10000}
                  required
                  value={form.points}
                  onChange={(e) => setForm({ ...form, points: e.target.value })}
                />
              </Field>
              <Field label="Reason" htmlFor="adj-reason" required hint="Recorded permanently in the audit trail.">
                <input
                  id="adj-reason"
                  className="input"
                  minLength={3}
                  maxLength={1000}
                  required
                  value={form.reason}
                  onChange={(e) => setForm({ ...form, reason: e.target.value })}
                />
              </Field>
            </div>
            <ConfirmButton
              label={busy ? 'Working' : 'Append adjustment'}
              confirmLabel="Confirm adjustment"
              variant="primary"
              disabled={busy || !elevated || !effectiveStageId || !effectiveTeamId || !pointsOk || !reasonOk}
              onConfirm={() => void apply()}
              title={
                !elevated
                  ? 'Requires identity confirmation above'
                  : !pointsOk
                    ? 'Points must be nonzero, at most 10000 in magnitude, with two decimals'
                    : 'Appends an immutable ledger entry'
              }
            />
          </form>
          {teams.length === 0 && teamsQ.data && (
            <p className="muted small" style={{ marginTop: 8 }}>No teams exist for this event yet.</p>
          )}
        </>
      )}
    </Panel>
    </div>
  )
}

/* ---------- supported rescore (organizer | admin + step-up) ---------- */

export function RescoreSection({ eventId, role }: { eventId: string; role: Role | null }) {
  const queryClient = useQueryClient()
  const canOperate = role === 'organizer' || role === 'admin'
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [submissionId, setSubmissionId] = useState('')
  const [reason, setReason] = useState('')
  const [stepUpUntil, setStepUpUntil] = useState<number | null>(null)
  const { nowMs, elevated } = useStepUpWindow(stepUpUntil)

  const reasonOk = reason.trim().length >= 3 && reason.trim().length <= 500

  async function queue() {
    // PDF-MIN-13: same in-path elevation check as apply(); the disabled
    // ConfirmButton alone does not stop an Enter-key form submit.
    if (!elevated) {
      setError('Confirm your password in the step-up panel before queueing a rescore.')
      return
    }
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      const res = await postRescore(submissionId.trim(), reason.trim())
      setNotice(
        `Rescore queued for submission ${res.submission_id.slice(0, 8)}. The evaluator re-runs it; ledger entries stay append-only.`,
      )
      setSubmissionId('')
      setReason('')
      await queryClient.invalidateQueries({ queryKey: ['admin-live', eventId] })
    } catch (err) {
      if (needsStepUp(err)) setStepUpUntil(null)
      setError(err instanceof ApiRequestError ? adminErrorText(err) : 'The rescore request failed.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <Panel title="Supported rescore" actions={!elevated ? <StepUpGateHint /> : undefined}>
      <p className="muted small" style={{ marginTop: 0 }}>
        Re-runs the deterministic evaluator for one terminal bug report submission on an unpublished stage (matched,
        duplicate, auto-rejected, decided, ledgered or disputed). Published stages use reversal entries instead. The
        request is audited; a reason of 3 to 500 characters is required.
      </p>
      {!canOperate ? (
        <p className="muted small">Rescore requests require an organizer or administrator session.</p>
      ) : (
        <>
          <StepUpPanel
            stepUpUntil={stepUpUntil}
            onStepUp={setStepUpUntil}
            nowMs={nowMs}
            note="Rescore requests require a fresh password confirmation, valid for 5 minutes."
          />
          {error && <div className="banner banner-tone-danger" role="alert">{error}</div>}
          {notice && <div className="banner banner-tone-ok" role="status">{notice}</div>}
          <form
            onSubmit={(e) => { e.preventDefault(); void queue() }}
            className="stack panel-2"
            style={{ gap: 12, padding: 14 }}
            aria-label="Rescore a submission"
          >
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 12 }}>
              <Field
                label="Submission id"
                htmlFor="rescore-sub"
                required
                hint="Find the id in the review queue on the evaluations page or the submissions export."
              >
                <input
                  id="rescore-sub"
                  className="input mono-input"
                  required
                  value={submissionId}
                  onChange={(e) => setSubmissionId(e.target.value)}
                  placeholder="submission UUID"
                />
              </Field>
              <Field label="Reason" htmlFor="rescore-reason" required hint="3 to 500 characters, audited.">
                <input
                  id="rescore-reason"
                  className="input"
                  minLength={3}
                  maxLength={500}
                  required
                  value={reason}
                  onChange={(e) => setReason(e.target.value)}
                />
              </Field>
            </div>
            <ConfirmButton
              label={busy ? 'Working' : 'Queue rescore'}
              confirmLabel="Confirm rescore"
              variant="primary"
              disabled={busy || !elevated || !submissionId.trim() || !reasonOk}
              onConfirm={() => void queue()}
              title={
                !elevated
                  ? 'Requires identity confirmation above'
                  : !reasonOk
                    ? 'A reason of at least 3 characters is required'
                    : 'Resets the submission and re-enqueues the evaluator'
              }
            />
          </form>
        </>
      )}
    </Panel>
  )
}
