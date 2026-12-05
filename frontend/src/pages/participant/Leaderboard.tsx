import { useQuery } from '@tanstack/react-query'
import { api, ApiRequestError } from '../../lib/api'
import type { LeaderboardResponse, StateResponse } from '../../lib/types'
import { fmtDateTime, fmtPoints } from '../../lib/format'
import { useTeamQuery } from '../../lib/event-session'
import { Chip, EmptyState, ErrorBanner, LoadingShell, PageHeader, Panel, Podium, StatusChip } from '../../ui/components'

const PENDING_RELEASE = 'Results pending release'

export default function Leaderboard() {
  const stateQ = useQuery({
    queryKey: ['state'],
    queryFn: () => api<StateResponse>('/v1/state'),
    // REM-055: visibility-aware backoff - 10 s while the round is active,
    // 60 s otherwise; hidden tabs pause (react-query skips background
    // refetches) and a 304/empty body keeps the previous cached payload.
    refetchInterval: (query) => ((query.state.data as StateResponse | undefined)?.round?.status === 'active' ? 10_000 : 60_000),
    staleTime: 5_000,
  })
  // Own-team marking for the podium; shared ['team'] cache with the shell.
  const teamQ = useTeamQuery()
  const myTeamId = teamQ.data?.team_id
  const stageId = stateQ.data?.round?.id ?? null
  const visibility = stateQ.data?.leaderboard_visibility ?? 'hidden'
  // REM-055: the state payload carries a leaderboard_version marker; feeding
  // it into the snapshot query key means the board is only re-fetched when
  // the version moves, a fresh stage appears, or the tab becomes visible.
  const leaderboardVersion = stateQ.data?.leaderboard_version ?? 0

  const lbQ = useQuery({
    queryKey: ['leaderboard', stageId, leaderboardVersion],
    queryFn: () => api<LeaderboardResponse>(`/v1/leaderboard/${stageId}`),
    enabled: !!stageId,
    // The poll interval collapses to false once the snapshot's own version
    // matches the state marker, so unchanged boards stop re-downloading.
    refetchInterval: (query) => {
      const data = query.state.data as LeaderboardResponse | undefined
      const changed = data !== undefined && (data.version ?? 0) !== leaderboardVersion
      return changed ? 20_000 : false
    },
    refetchIntervalInBackground: false,
    staleTime: 5_000,
  })

  // REM-049: pre-release the results endpoint answers 409 RELEASE_BLOCKED;
  // the leaderboard surface shows the pending state, not an error crash.
  const blocked = lbQ.error instanceof ApiRequestError && lbQ.error.code === 'RELEASE_BLOCKED'

  if (stateQ.isLoading) return <LoadingShell label="Loading round state" />
  if (stateQ.isError) return <ErrorBanner error={stateQ.error} onRetry={() => void stateQ.refetch()} />
  if (!stageId) {
    return (
      <EmptyState
        title="No stage to rank"
        note="The leaderboard activates when the event has a configured stage. Check the dashboard for round status."
      />
    )
  }

  return (
    <div className="console-page stack-lg">
      <PageHeader
        eyebrow="Participant console / Records"
        title="Leaderboard"
        lede="Published standings for the current stage. Tie-break order: total score, then fewer invalid reports, then the earlier last accepted finding."
        chips={
          <>
            <StatusChip value={visibility} />
            <Chip tone="muted">stage {stageId.slice(0, 8)}</Chip>
            {lbQ.data?.generated_at && <Chip tone="muted">snapshot {fmtDateTime(lbQ.data.generated_at)}</Chip>}
          </>
        }
      />

      {lbQ.isLoading && <LoadingShell label="Loading leaderboard" />}
      {lbQ.isError && !blocked && <ErrorBanner error={lbQ.error} onRetry={() => void lbQ.refetch()} />}

      {blocked && (
        <Panel exhibit="EX-01" title="Release status">
          <EmptyState
            title={PENDING_RELEASE}
            note="Evaluation has not been released for this stage yet. The board fills in when the organizers publish results; this page polls while you wait."
          />
        </Panel>
      )}

      {lbQ.data && !lbQ.data.visible && (
        <Panel exhibit="EX-01" title="Visibility">
          <EmptyState
            title="The leaderboard is hidden for this round"
            note={lbQ.data.message ?? 'The stage configuration keeps team ranking hidden until the organizers change the visibility mode or release results.'}
          />
        </Panel>
      )}

      {lbQ.data?.visible && !lbQ.data.snapshot && (
        <Panel exhibit="EX-01" title="Snapshots">
          <EmptyState
            title="No results published yet"
            note={lbQ.data.message ?? 'Snapshots appear once evaluation produces team totals. This page polls while you wait.'}
          />
        </Panel>
      )}

      {lbQ.data?.snapshot && (
        <Panel exhibit="EX-02" title="Team ranking">
          {visibility === 'frozen' && (
            <p className="muted small" style={{ marginBottom: 10 }}>
              Frozen mode: this snapshot is delayed by the configured interval, not live.
            </p>
          )}
          {lbQ.data.snapshot.rows.length > 0 && (
            <div style={{ marginBottom: 14 }}>
              <Podium rows={lbQ.data.snapshot.rows.slice(0, 3)} myTeamId={myTeamId} />
            </div>
          )}
          <div className="table-scroll table-dense">
            <table className="table">
              <caption className="sr-only">Team ranking by score</caption>
              <thead>
                <tr>
                  <th scope="col">Rank</th>
                  <th scope="col">Team</th>
                  <th scope="col" className="num">Score</th>
                  <th scope="col" className="num">Invalid reports</th>
                  <th scope="col">Last accepted</th>
                </tr>
              </thead>
              <tbody>
                {lbQ.data.snapshot.rows.map((r) => (
                  <tr key={r.team_id}>
                    <td className="mono">{r.rank}</td>
                    <td>{r.team_name}</td>
                    <td className="num">{fmtPoints(r.score)}</td>
                    <td className="num">{r.invalid_reports}</td>
                    <td className="mono small">{r.last_accepted_at ? fmtDateTime(r.last_accepted_at) : ''}</td>
                  </tr>
                ))}
                {lbQ.data?.snapshot.rows.length === 0 && (
                  <tr>
                    <td colSpan={5} className="muted">No teams recorded yet.</td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
          <p className="muted small" style={{ marginTop: 10 }}>
            Tie-break order: total score, then fewer invalid reports, then the earlier last accepted finding.
          </p>
        </Panel>
      )}
    </div>
  )
}
