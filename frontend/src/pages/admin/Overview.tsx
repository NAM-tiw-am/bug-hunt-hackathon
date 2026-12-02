import { useQuery } from '@tanstack/react-query'
import { api } from '../../lib/api'
import type { SystemHealth } from '../../lib/types'
import { Panel, Chip, StatusChip, KVRow, EmptyState, ErrorBanner, LoadingShell } from '../../ui/components'
import { StatTile } from '../../admin/ui'
import { fmtDateTime } from '../../lib/format'

/** Live control-room payload from GET /v1/admin/events/{id}/live (ADM-LV-01). */
interface LiveOps {
  teams: number
  participants_online_estimate: number
  submission_counts: Record<string, number>
  job_queue: {
    oldest_queued_age_s: number
    dead_letters: number
    dead_letter_jobs: { id: string; kind: string; last_error: string }[]
  }
  review_backlog: number
  stages: { id: string; name: string; kind: string; ordinal: number; status: string }[]
  health: Record<string, string>
  kill_switches: Record<string, boolean>
}

/** Audit trail row from GET /v1/admin/audit (tenant-scoped, cursor-paginated). */
interface AuditEntry {
  seq: number
  ts: string
  actor_role: string
  action: string
  entity_type: string
  entity_id: string
}

export default function Overview() {
  const eventsQ = useQuery({
    queryKey: ['admin-events'],
    queryFn: () => api<{ events: { id: string; name: string; status: string }[] }>('/v1/admin/events'),
  })
  const eventId = eventsQ.data?.events[0]?.id ?? null

  const liveQ = useQuery({
    queryKey: ['admin-live', eventId],
    queryFn: () => api<LiveOps>(`/v1/admin/events/${eventId}/live`),
    enabled: !!eventId,
    refetchInterval: 15_000,
    retry: false,
  })

  const healthQ = useQuery({
    queryKey: ['admin-health'],
    queryFn: () => api<SystemHealth>('/v1/admin/system/health'),
    refetchInterval: 10_000,
    retry: false,
  })

  const auditQ = useQuery({
    queryKey: ['admin-audit'],
    queryFn: () => api<{ entries: AuditEntry[]; total: number }>('/v1/admin/audit?limit=25'),
    enabled: !!eventId,
    refetchInterval: 30_000,
    retry: false,
  })

  const submissionCounts = liveQ.data?.submission_counts ?? {}
  const event = eventsQ.data?.events[0]
  const serverHealthy = healthQ.data ? healthQ.data.databases.app === 'ok' || String(healthQ.data.databases.app) === 'up' : null
  const deadJobs = liveQ.data?.job_queue.dead_letters ?? 0

  return (
    <div className="stack-lg">
      <div className="admin-page-head">
        <div>
          <span className="exhibit-num">OPERATIONS / OVERVIEW</span>
          <h1 className="display admin-page-title">{event ? event.name : 'Event'} control room</h1>
          <p className="muted small" style={{ marginTop: 6, maxWidth: '70ch' }}>
            Live counts, stage state, queue depth and the tenant audit trail, read from the platform API. No local or
            sample data: every number below comes from the server.
          </p>
        </div>
      </div>

      {eventsQ.isLoading && <LoadingShell label="Loading events" />}
      {eventsQ.isError && <ErrorBanner error={eventsQ.error} onRetry={() => void eventsQ.refetch()} />}
      {eventsQ.data && !event && (
        <EmptyState
          title="No event configured"
          note="Create an event through the setup console before the control room has anything to monitor."
        />
      )}

      {eventId && (
        <>
          <div className="stat-grid">
            <StatTile label="Teams" value={liveQ.data?.teams ?? 0} sub={liveQ.isLoading ? 'loading' : 'from /admin/events live'} />
            <StatTile label="Participants" value={liveQ.data?.participants_online_estimate ?? 0} tone="signal" />
            <StatTile label="Review backlog" value={liveQ.data?.review_backlog ?? 0} tone="warn" />
            <StatTile label="Dead jobs" value={deadJobs} tone={deadJobs > 0 ? 'danger' : 'ok'} />
            <StatTile
              label="Submissions received"
              value={submissionCounts.received ?? 0}
              sub={Object.entries(submissionCounts).map(([k, v]) => `${k}: ${v}`).join(' · ') || 'none'}
            />
            <StatTile
              label="Server health"
              value={healthQ.isLoading ? '...' : healthQ.isError ? 'unknown' : serverHealthy ? 'Operational' : 'Check'}
              tone={healthQ.isError ? 'muted' : serverHealthy ? 'ok' : 'warn'}
              sub={healthQ.isError ? 'monitoring API unreachable' : 'from /v1/admin/system/health'}
            />
          </div>

          <div className="two-col">
            <Panel title="Stages">
              {liveQ.isLoading && <LoadingShell label="Loading stages" />}
              {liveQ.isError && <ErrorBanner error={liveQ.error} onRetry={() => void liveQ.refetch()} />}
              {liveQ.data && liveQ.data.stages.length === 0 && (
                <EmptyState title="No stages" note="Create a stage from the setup console to run the event." />
              )}
              {liveQ.data && liveQ.data.stages.length > 0 && (
                <div className="ruled">
                  {liveQ.data.stages.map((stage) => (
                    <KVRow key={stage.id} k={`${stage.ordinal}. ${stage.name} (${stage.kind})`} v={<StatusChip value={stage.status} />} mono={false} />
                  ))}
                </div>
              )}
            </Panel>

            <Panel title="Server status">
              {healthQ.isLoading && <LoadingShell label="Loading system health" />}
              {healthQ.isError && <p className="muted small">Monitoring API unreachable.</p>}
              {healthQ.data && (
                <div className="ruled">
                  <KVRow k="database app" v={<StatusChip value={String(healthQ.data.databases.app)} />} mono={false} />
                  <KVRow k="database gt" v={<StatusChip value={String(healthQ.data.databases.gt)} />} mono={false} />
                  <KVRow k="environment" v={healthQ.data.environment} />
                  <KVRow k="runner" v={healthQ.data.runner_enabled ? 'enabled' : 'disabled'} />
                  <KVRow k="oldest queued job" v={`${healthQ.data.oldest_queued_job_age_s}s`} />
                </div>
              )}
            </Panel>
          </div>

          <Panel title="Audit trail (latest)" actions={<Chip tone="muted" size="lg">{auditQ.data?.total ?? 0} total</Chip>}>
            {auditQ.isLoading && <LoadingShell label="Loading audit trail" />}
            {auditQ.isError && <ErrorBanner error={auditQ.error} onRetry={() => void auditQ.refetch()} />}
            {auditQ.data && auditQ.data.entries.length === 0 && (
              <EmptyState title="No audit entries" note="Actions recorded by the platform append here." />
            )}
            {auditQ.data && auditQ.data.entries.length > 0 && (
              <div className="ruled" style={{ maxHeight: 460, overflowY: 'auto' }}>
                {auditQ.data.entries.map((entry) => (
                  <div key={entry.seq} className="activity-row">
                    <span className="mono small muted">{fmtDateTime(entry.ts)}</span>
                    <span>
                      <span className="mono small" style={{ color: 'var(--signal)' }}>{entry.action}</span>{' '}
                      <span className="muted small">{entry.entity_type} {entry.entity_id}</span>
                      <span className="muted small" style={{ display: 'block' }}>by role {entry.actor_role}</span>
                    </span>
                  </div>
                ))}
              </div>
            )}
          </Panel>

          {deadJobs > 0 && (
            <Panel title="Dead jobs (latest 10)">
              <div className="ruled">
                {liveQ.data?.job_queue.dead_letter_jobs?.map((job) => (
                  <KVRow key={job.id} k={job.kind} v={<span className="muted small">{job.last_error}</span>} />
                ))}
              </div>
            </Panel>
          )}
        </>
      )}
    </div>
  )
}
