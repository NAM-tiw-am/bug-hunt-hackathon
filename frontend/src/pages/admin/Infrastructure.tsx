import { useQuery } from '@tanstack/react-query'
import { api } from '../../lib/api'
import type { SystemHealth } from '../../lib/types'
import { Panel, Button, Chip, StatusChip, KVRow } from '../../ui/components'

/** Infrastructure page: real platform telemetry only.

 * The old page carried a fabricated metric time series and a made-up service
 * board; both are gone. What remains is what the platform actually measures:
 * database reachability, job queue depth and the runner/AI kill switches from
 * GET /v1/admin/system/health, refreshed on an interval an organizer can
 * control manually too.
 */
export default function Infrastructure() {
  const healthQ = useQuery({
    queryKey: ['admin-health'],
    queryFn: () => api<SystemHealth>('/v1/admin/system/health'),
    refetchInterval: 10_000,
    retry: false,
  })

  return (
    <div className="stack-lg">
      <div className="admin-page-head">
        <div>
          <span className="exhibit-num">SYSTEMS</span>
          <h1 className="display admin-page-title">Infrastructure</h1>
          <p className="muted small" style={{ marginTop: 6, maxWidth: '72ch' }}>
            Server monitoring for the live event, read from the platform health API. Only measured values are shown;
            there is no simulated telemetry on this page.
          </p>
        </div>
        <Chip tone={healthQ.isError ? 'danger' : 'ok'} size="lg">{healthQ.isError ? 'unreachable' : 'live'}</Chip>
      </div>

      <Panel title="Platform health" actions={<Button size="sm" onClick={() => void healthQ.refetch()}>Refresh</Button>}>
        {healthQ.isLoading && <span className="loading-inline">Loading</span>}
        {healthQ.isError && (
          <p className="muted small">
            Monitoring API unreachable. No values are shown rather than a fabricated series.
          </p>
        )}
        {healthQ.data && (
          <div className="ruled">
            <KVRow k="database app" v={<StatusChip value={String(healthQ.data.databases.app)} />} mono={false} />
            <KVRow k="database gt (ground truth)" v={<StatusChip value={String(healthQ.data.databases.gt)} />} mono={false} />
            {Object.entries(healthQ.data.jobs).map(([status, count]) => (
              <KVRow key={status} k={`jobs: ${status.replaceAll('_', ' ')}`} v={String(count)} />
            ))}
            <KVRow k="oldest queued job" v={`${healthQ.data.oldest_queued_job_age_s}s`} />
            <KVRow k="profile" v={healthQ.data.profile} />
            <KVRow k="environment" v={healthQ.data.environment} />
            <KVRow k="runner" v={healthQ.data.runner_enabled ? 'enabled' : 'disabled'} />
            <KVRow k="ai assessment" v={healthQ.data.ai_assessment_enabled ? 'enabled' : 'disabled'} />
          </div>
        )}
      </Panel>

      <p className="muted small">
        Job depth and dead letters are operator signals, not participant-facing data. Code execution stays disabled by
        design in this deployment (ADR-010); report scoring is reviewer-driven.
      </p>
    </div>
  )
}
