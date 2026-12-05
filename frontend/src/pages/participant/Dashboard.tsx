// Participant dashboard: the primary authenticated landing experience.
//
// Replaces the v1 Lobby for the four-level flow. Hierarchy:
//   1. The single server-derived Continue/Resume action.
//   2. Level status list, team, points, leaderboard, announcements.
// All state comes from the server (GET /v1/progress, /v1/levels, /v1/team,
// /v1/team/score, /v1/leaderboard/{level_stage_id}); the browser never
// derives progression, scores or rank locally.
//
// Polling (REM-055): fixed-interval polling is replaced with
// visibility-aware conditional polling - see lib/event-session's
// refetchIntervalInBackground note. Pages suspend their intervals while the
// tab is hidden (react-query default) and the leaderboard poll here only
// refetches when the /v1/state-derived version marker moves; a 304/empty
// body from the ETag-aware wrappers keeps the previous data.

import { useMemo, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { isDoneStatus, recoverLevel } from '../../lib/api-levels'
import type { LevelSummary } from '../../lib/api-levels'
import {
  deriveResume,
  levelStatusLabel,
  useAnnouncementsQuery,
  useLevelsQuery,
  useProgressQuery,
  useServerNow,
  useStateQuery,
  useTeamQuery,
  useTeamPointsQuery,
} from '../../lib/event-session'
import { EventProgressBar } from '../../components/event/ProgressBar'
import { EventWarnings } from '../../components/event/Warnings'
import { PreFlightCheckCard } from './PreFlightCheck'
import { api, ApiRequestError } from '../../lib/api'
import type { LeaderboardResponse } from '../../lib/types'
import { useAuth } from '../../lib/auth'
import { fmtDateTime, fmtPoints } from '../../lib/format'
import { PageHeader, Panel, Progress, Stat, StatGrid, Button, Chip, EmptyState, ErrorBanner, LoadingShell, StatusChip } from '../../ui/components'
import {
  ChevronRightIcon,
  ReceiptIcon,
  ShieldIcon,
  SubmitArrowIcon,
  TrophyIcon,
  UserIcon,
} from '../../ui/icons'

export default function Dashboard() {
  const { acceptRules } = useAuth()
  const navigate = useNavigate()
  const nowMs = useServerNow()
  const levelsQ = useLevelsQuery()
  const progressQ = useProgressQuery()
  const teamQ = useTeamQuery()
  const pointsQ = useTeamPointsQuery()

  // Clock-skew source for the pre-event system check (REM-073); the shared
  // ['state'] query (now centralized in event-session.useStateQuery, also
  // feeding the console shell countdown) backs the leaderboard version
  // marker below.
  const stateQ = useStateQuery()

  // REM-055: /v1/state exposes a leaderboard_version marker. It is fed into
  // the leaderboard query key below, so a version bump re-arms that poll
  // instead of a blind fixed interval.
  const leaderboardVersion = stateQ.data?.leaderboard_version ?? 0

  const resume = deriveResume(progressQ.data, levelsQ.data)

  // Deliberate lifecycle states for the progress surface.
  const levelsError = levelsQ.error instanceof ApiRequestError ? levelsQ.error : null
  const lifecycleNote = useMemo(() => {
    if (!levelsError) return null
    if (levelsError.code === 'LEVEL_NOT_OPEN') return 'The event is not running yet. The dashboard fills in once the schedule is live.'
    if (levelsError.code === 'RULES_NOT_ACCEPTED') return 'Accept the competition rules to join the event.'
    if (levelsError.code === 'AUTH_FORBIDDEN') return 'Your account is not on a team yet. Ask the organizers to add you.'
    return null
  }, [levelsError])

  return (
    <div className="console-page">
      <EventProgressBar levels={levelsQ.data} progress={progressQ.data} nowMs={nowMs} />
      <div>
        <EventWarnings levels={levelsQ.data} progress={progressQ.data} nowMs={nowMs} deadlineModal={false} />

        <PageHeader
          eyebrow="Participant console / Fall Back"
          title="Dashboard"
          lede="Your team, your position, and the work still ahead. Progression, points, and standings all come from the server."
          chips={teamQ.data ? <Chip tone="info" size="lg">{teamQ.data.team_name}</Chip> : undefined}
        />

        {teamQ.data?.repo_option && (
          <p className="small muted" style={{ marginTop: -8 }}>
            Repository locked: <span className="mono">{teamQ.data.repo_option.title}</span> (Option {teamQ.data.repo_option.option_key}, by{' '}
            {teamQ.data.repo_option.locked_by_name})
          </p>
        )}

        {lifecycleNote && (
          <div className="banner banner-tone-info" role="status">
            <span className="banner-title">{lifecycleNote}</span>
            {levelsError?.code === 'RULES_NOT_ACCEPTED' && (
              <div>
                <Button size="sm" onClick={() => void acceptRules()}>
                  Accept rules
                </Button>
              </div>
            )}
          </div>
        )}
        {levelsError && !lifecycleNote && <ErrorBanner error={levelsError} title="Could not load event progress" onRetry={() => void levelsQ.refetch()} />}

        {/* Primary action: exactly one. */}
        <Panel exhibit="EX-02" title="Next step" className="resume-panel">
          <div style={{ display: 'flex', gap: 16, alignItems: 'center', flexWrap: 'wrap' }}>
            <Button
              variant="primary"
              disabled={resume.target === null}
              onClick={() => resume.target && navigate(resume.target)}
              ariaLabel={resume.label}
            >
              {resume.label}
            </Button>
            <div style={{ minWidth: 220, flex: 1 }}>
              {resume.note && <div className="small muted">{resume.note}</div>}
              {resume.target === null && resume.kind === 'unknown' && <span className="loading-inline">Reading server progress</span>}
              {resume.target !== null && resume.node === 'exec' && (
                <div className="small muted">The workspace restores your saved draft automatically.</div>
              )}
            </div>
          </div>
        </Panel>

        <div className="grid-2" style={{ marginTop: 18 }}>
          <div className="stack">
            <LevelListCard levelsQ={levelsQ} progressQ={progressQ} />
            <TeamCard />
          </div>
          <div className="stack">
            <PointsCard levelsQ={levelsQ} pointsQ={pointsQ} />
            <LeaderboardCard levelsQ={levelsQ} versionTick={leaderboardVersion} />
            <PreFlightCheckCard serverTimeIso={stateQ.data?.server_time ?? null} />
            <AnnouncementsCard />
          </div>
        </div>

        <Panel exhibit="EX-07" title="Records" className="records-panel">
          <div className="quick-actions">
            <Link to="/app/submissions">
              <span className="quick-actions__icon"><SubmitArrowIcon size={16} /></span>
              <span>
                <strong>Flag submissions</strong>
                <small>Receipts for every flag and bug report you file</small>
              </span>
              <ChevronRightIcon size={14} />
            </Link>
            <Link to="/app/results">
              <span className="quick-actions__icon"><ReceiptIcon size={16} /></span>
              <span>
                <strong>Results</strong>
                <small>Per-stage verdicts once the server releases them</small>
              </span>
              <ChevronRightIcon size={14} />
            </Link>
            <Link to="/app/leaderboard">
              <span className="quick-actions__icon"><TrophyIcon size={16} /></span>
              <span>
                <strong>Leaderboard</strong>
                <small>Published standings for each level</small>
              </span>
              <ChevronRightIcon size={14} />
            </Link>
            <Link to="/app/account">
              <span className="quick-actions__icon"><UserIcon size={16} /></span>
              <span>
                <strong>Account</strong>
                <small>Sessions, device list, and sign-out</small>
              </span>
              <ChevronRightIcon size={14} />
            </Link>
          </div>
          <p className="small muted" style={{ marginTop: 12, display: 'flex', gap: 6, alignItems: 'center' }}>
            <ShieldIcon size={13} />
            <span>
              Event rules and details: <Link to="/event">Event details</Link>, <Link to="/rules">Rules</Link>.
            </span>
          </p>
        </Panel>
      </div>
    </div>
  )
}

/* ---------- level status list ---------- */

// Stage statuses the recover endpoint rejects outright with ROUND_ENDED
// (backend/app/routers/levels.py, recover_missed_level); every other stage
// status passes the server's status check.
const RECOVER_BLOCKED_STAGE_STATUSES = new Set(['ended', 'evaluating', 'released', 'final'])

/**
 * Frontend mirror of the recover endpoint's ROUND_ENDED gate: the stage must
 * not have moved past its window, and the participant's own effective end
 * (ends_at_effective, computed server-side with the same flow._effective_end
 * the endpoint compares) plus grace must still cover the server-corrected
 * now. Advisory only: the server stays authoritative; an unknown clock or a
 * window-less stage keeps the action offered so server truth can decide.
 */
function recoverWindowPlausiblyOpen(row: LevelSummary, nowMs: number | null): boolean {
  if (RECOVER_BLOCKED_STAGE_STATUSES.has(row.status)) return false
  if (row.ends_at_effective === null || nowMs === null) return true
  const effEndMs = new Date(row.ends_at_effective).getTime()
  if (Number.isNaN(effEndMs)) return true
  return nowMs <= effEndMs + row.grace_seconds * 1000
}

function LevelListCard({
  levelsQ,
  progressQ,
}: {
  levelsQ: ReturnType<typeof useLevelsQuery>
  progressQ: ReturnType<typeof useProgressQuery>
}) {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const pointer = progressQ.data?.pointer ?? null
  const nowMs = useServerNow()
  const [recovering, setRecovering] = useState<number | null>(null)
  const [recoverFailure, setRecoverFailure] = useState<{ levelNo: number; err: ApiRequestError } | null>(null)

  // F-B-02 frontend wiring: POST /v1/levels/{n}/recover reopens a level the
  // deadline auto-submit recorded as missed. On success the levels, progress
  // and team queries invalidate, so the pointer-derived resume card follows
  // the reopened level; server errors (ROUND_ENDED when the window or grace
  // closed, VALIDATION_ERROR for a non-missed level) surface verbatim with a
  // Retry control. One recover at a time by intent: each successful recover
  // moves the shared pointer back, so parallel recovers would race the
  // pointer to an arbitrary last writer.
  async function runRecover(levelNo: number) {
    setRecoverFailure(null)
    setRecovering(levelNo)
    try {
      await recoverLevel(levelNo)
      void queryClient.invalidateQueries({ queryKey: ['levels'] })
      void queryClient.invalidateQueries({ queryKey: ['progress'] })
      void queryClient.invalidateQueries({ queryKey: ['team'] })
    } catch (err) {
      const apiErr =
        err instanceof ApiRequestError
          ? err
          : new ApiRequestError({
              code: 'RECOVER_FAILED',
              serverMessage: 'The level could not be reopened. Try again.',
              status: 0,
              network: true,
            })
      setRecoverFailure({ levelNo, err: apiErr })
    } finally {
      setRecovering(null)
    }
  }

  const recoverFailureBanner =
    recoverFailure === null ? null : (
      <ErrorBanner
        error={recoverFailure.err}
        title="Could not reopen the level"
        onRetry={() => void runRecover(recoverFailure.levelNo)}
      />
    )

  return (
    <Panel exhibit="EX-03" title="Level status">
      {!levelsQ.data && !levelsQ.isError && <LoadingShell label="Loading levels" />}
      {levelsQ.isError && <ErrorBanner error={levelsQ.error} />}
      {levelsQ.data && (
        <div>
          {/* The banner sits above the rows so it stays visible on a long list. */}
          {recoverFailureBanner}
          {levelsQ.data.levels.map((l) => {
            const isCurrent = pointer !== null && pointer.level_no === l.level_no && pointer.node !== 'done'
            const done = isDoneStatus(l.participant_status)
            const missed = l.participant_status === 'missed'
            // The recover gate is enforced server-side; this mirror only
            // decides whether offering the action makes sense. It reuses the
            // row's ends_at_effective, which the backend computes with the
            // same flow._effective_end the recover endpoint compares against,
            // so a window the server would reject with ROUND_ENDED renders a
            // muted chip instead of an always-failing button. An unknown
            // clock (nowMs null) keeps the button: server truth stays the
            // fallback for every case the mirror cannot see (personal time
            // adjustments added after the auto-submit sweep ran, for one).
            const recoverOffered = missed && recoverWindowPlausiblyOpen(l, nowMs)
            return (
              <div
                key={l.level_no}
                className={`level-row ${isCurrent ? 'is-current' : ''} ${done ? 'is-completed' : ''} ${missed ? 'is-locked' : ''}`}
              >
                <span className="level-row__node">{String(l.level_no).padStart(2, '0')}</span>
                <span className="level-row__main">
                  <span className="level-row__title">
                    <strong>{l.name}</strong>
                    <StatusChip value={l.participant_status} />
                    {isCurrent && <span className="level-row__now">NOW</span>}
                  </span>
                  <span className="level-row__meta">
                    {l.gate_reason || (l.max_points !== null ? `Max ${fmtPoints(l.max_points)} points` : '')}
                  </span>
                </span>
                <span style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                  {recoverOffered && (
                    <Button size="sm" onClick={() => void runRecover(l.level_no)} disabled={recovering !== null}>
                      {recovering === l.level_no ? 'Recovering...' : 'Recover'}
                    </Button>
                  )}
                  {missed && !recoverOffered && (
                    <Chip tone="muted" title="The level window plus grace has closed, so the level can no longer be reopened">
                      window closed
                    </Chip>
                  )}
                  {isCurrent && pointer?.node === 'exec' && (
                    <Button size="sm" onClick={() => navigate(`/level/${l.level_no}/run`)}>
                      Open workspace
                    </Button>
                  )}
                  {isCurrent && pointer?.node === 'explain' && (
                    <Button size="sm" onClick={() => navigate(`/level/${l.level_no}/explain`)}>
                      Open
                    </Button>
                  )}
                  {done && <Chip tone="ok">done</Chip>}
                </span>
              </div>
            )
          })}
        </div>
      )}
    </Panel>
  )
}

/* ---------- team ---------- */

function TeamCard() {
  const teamQ = useTeamQuery()
  return (
    <Panel exhibit="EX-04" title="Team">
      {!teamQ.data && !teamQ.isError && <LoadingShell label="Loading team" />}
      {teamQ.isError && <ErrorBanner error={teamQ.error} />}
      {teamQ.data && (
        <div className="table-scroll table-dense">
          <table className="table">
            <caption className="sr-only">Team members and per-level status</caption>
            <thead>
              <tr>
                <th scope="col">Member</th>
                <th scope="col">L1</th>
                <th scope="col">L2</th>
                <th scope="col">L3</th>
                <th scope="col">L4</th>
              </tr>
            </thead>
            <tbody>
              {teamQ.data.members.map((m) => (
                <tr key={m.id}>
                  <td>
                    {m.name}
                    {m.is_lead && (
                      <span className="chip chip-tone-signal" style={{ marginLeft: 8 }}>
                        lead
                      </span>
                    )}
                  </td>
                  {[1, 2, 3, 4].map((n) => (
                    <td key={n}>
                      <span className={m.levels[String(n)] === 'missed' ? 'mono' : 'mono small'}>{levelStatusLabel(m.levels[String(n)])}</span>
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Panel>
  )
}

/* ---------- points ---------- */

function PointsCard({
  levelsQ,
  pointsQ,
}: {
  levelsQ: ReturnType<typeof useLevelsQuery>
  pointsQ: ReturnType<typeof useTeamPointsQuery>
}) {
  const data = pointsQ.data
  const completedLevels = (levelsQ.data?.levels ?? []).filter((level) => isDoneStatus(level.participant_status))
  const pointsByLevel = new Map(data?.levels.map((level) => [level.level_no, level]) ?? [])
  return (
    <Panel exhibit="EX-05" title="Points">
      {!data && !pointsQ.isError && <LoadingShell label="Loading points" />}
      {pointsQ.isError && <ErrorBanner error={pointsQ.error} />}
      {data && (
        <div className="stack">
          <StatGrid ariaLabel="Points summary">
            <Stat
              label="Total points"
              value={data.points === null ? 'Calculating' : fmtPoints(data.points)}
              sub={data.released ? 'Released evaluations' : 'Waiting on evaluation release'}
              tone="signal"
            />
            <Stat label="Completed levels" value={String(completedLevels.length)} sub="of 4 levels" />
          </StatGrid>
          {completedLevels.map((level) => {
            const result = pointsByLevel.get(level.level_no)
            const maxPoints = result?.max_points ?? level.max_points
            const value =
              result?.evaluation_status === 'not_released'
                ? 'Not released'
                : result?.evaluation_status !== 'complete'
                  ? 'Evaluating'
                  : maxPoints === null
                    ? fmtPoints(result.score)
                    : `${fmtPoints(result.score)} / ${fmtPoints(maxPoints)}`
            return (
              <div key={level.level_no} className="stack" style={{ gap: 6 }}>
                <div className="kv-row">
                  <span className="kv-key">L{level.level_no}</span>
                  <span className="kv-val">{value}</span>
                </div>
                {result?.evaluation_status === 'complete' && maxPoints !== null && (
                  <Progress value={result.score ?? 0} total={maxPoints} tone="info" label={`Level ${level.level_no} score against its maximum`} />
                )}
              </div>
            )
          })}
        </div>
      )}
    </Panel>
  )
}

/* ---------- leaderboard ---------- */

function LeaderboardCard({
  levelsQ,
  versionTick,
}: {
  levelsQ: ReturnType<typeof useLevelsQuery>
  /** /v1/state leaderboard_version marker; a change re-enables the poll. */
  versionTick: number
}) {
  const [stageChoice, setStageChoice] = useState<string>('')
  const stages = levelsQ.data?.levels ?? []
  const selectedStage = stageChoice || stages.find((s) => s.gate_allowed)?.stage_id || stages[0]?.stage_id || ''

  // REM-055: the interval collapses to false whenever the state version marker
  // has not moved, so an unchanged snapshot is not re-downloaded on every
  // tick; a version bump, stage change or window focus re-arms the poll.
  const boardQ = useQuery({
    queryKey: ['leaderboard', selectedStage, versionTick],
    queryFn: (): Promise<LeaderboardResponse> => api<LeaderboardResponse>(`/v1/leaderboard/${selectedStage}`),
    enabled: selectedStage !== '',
    refetchInterval: (query) => {
      const data = query.state.data as LeaderboardResponse | undefined
      const changed = data !== undefined && (data.version ?? 0) !== versionTick
      return changed ? 30_000 : false
    },
    refetchIntervalInBackground: false,
    staleTime: 4000,
  })

  const teamQ = useTeamQuery()
  const myTeamId = teamQ.data?.team_id

  return (
    <Panel
      exhibit="EX-06"
      title="Leaderboard"
      actions={
        stages.length > 0 ? (
          <label className="overline" htmlFor="board-stage" style={{ display: 'inline-flex', gap: 8, alignItems: 'center' }}>
            Level
            <select id="board-stage" className="select" value={selectedStage} onChange={(e) => setStageChoice(e.target.value)}>
              {stages.map((s) => (
                <option key={s.stage_id} value={s.stage_id}>
                  L{s.level_no}
                </option>
              ))}
            </select>
          </label>
        ) : undefined
      }
    >
      {!boardQ.isEnabled && <EmptyState title="No leaderboard stage available yet" />}
      {boardQ.isEnabled && !boardQ.data && !boardQ.isError && <LoadingShell label="Loading leaderboard" />}
      {boardQ.isError && <ErrorBanner error={boardQ.error} />}
      {boardQ.data && !boardQ.data.visible && (
        <div className="banner banner-tone-info" role="status">
          <span className="banner-title">Leaderboard hidden</span>
          <div className="small">{boardQ.data.message ?? 'The leaderboard is hidden for this level.'}</div>
        </div>
      )}
      {boardQ.data?.visible && boardQ.data.snapshot === null && (
        <EmptyState title="No results published yet" note="The server publishes snapshots as evaluations finish." />
      )}
      {boardQ.data?.visible && boardQ.data.snapshot && (
        <>
          <LeaderboardPodium rows={boardQ.data.snapshot.rows.slice(0, 3)} myTeamId={myTeamId} />
          <div className="table-scroll table-dense">
            <table className="table">
              <caption className="sr-only">Leaderboard for the selected level</caption>
              <thead>
                <tr>
                  <th scope="col">Rank</th>
                  <th scope="col">Team</th>
                  <th scope="col">Points</th>
                </tr>
              </thead>
              <tbody>
                {boardQ.data.snapshot.rows.map((r) => (
                  <tr key={r.team_id} className={r.team_id === myTeamId ? 'highlight-row' : ''}>
                    <td className="num">{r.rank}</td>
                    <td>
                      {r.team_name}
                      {r.team_id === myTeamId && <span className="chip chip-tone-signal" style={{ marginLeft: 8 }}>your team</span>}
                    </td>
                    <td className="num">{fmtPoints(r.score)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
      {boardQ.data?.visible && boardQ.data.snapshot && (
        <p className="small muted">Snapshot generated {fmtDateTime(boardQ.data.snapshot.generated_at)}</p>
      )}
    </Panel>
  )
}

/**
 * Top-of-board place cards for the three leading teams (arena podium
 * composition). Pure presentation over the published snapshot rows: rank,
 * team name, and score come verbatim from the server payload.
 */
function LeaderboardPodium({
  rows,
  myTeamId,
}: {
  rows: Array<{ team_id: string; team_name: string; rank: number; score: number }>
  myTeamId: string | undefined
}) {
  if (rows.length === 0) return null
  return (
    <div className="podium">
      {rows.map((r) => (
        <div
          key={r.team_id}
          className={`podium__card ${r.rank === 1 ? 'is-place-1' : ''} ${r.team_id === myTeamId ? 'is-own' : ''}`}
        >
          <span className="podium__rank">RANK {r.rank}</span>
          <strong>{r.team_name}</strong>
          <span className="podium__score">
            {fmtPoints(r.score)}
            <small>pts</small>
          </span>
          {r.team_id === myTeamId && <span className="podium__you">Your team</span>}
        </div>
      ))}
    </div>
  )
}

/* ---------- announcements ---------- */

function AnnouncementsCard() {
  const announcementsQ = useAnnouncementsQuery()
  const items = announcementsQ.data?.announcements ?? []
  return (
    <Panel exhibit="EX-08" title="Announcements">
      {items.length === 0 && <EmptyState title="No announcements" note="Organizer messages appear here during the event." />}
      {items.map((a) => (
        <div key={a.id} className="stack" style={{ borderBottom: '1px solid var(--line)', paddingBottom: 10 }}>
          <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
            <Chip tone={a.severity === 'critical' ? 'danger' : a.severity === 'warning' ? 'warn' : 'info'}>{a.severity}</Chip>
            <span className="small muted">{fmtDateTime(a.created_at)}</span>
          </div>
          <p style={{ margin: 0 }}>{a.body}</p>
        </div>
      ))}
    </Panel>
  )
}
