import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api, ApiRequestError } from '../../lib/api'
import type { LiveOps, SystemHealth } from '../../lib/types'
import { Panel, Chip, StatusChip, KVRow, Button, EmptyState, LoadingShell } from '../../ui/components'
import { useAuth } from '../../lib/auth'
import { fmtDateTime } from '../../lib/format'
import { adminErrorText, needsStepUp, StepUpGateHint, StepUpPanel, useStepUpWindow } from '../../components/StepUp'

interface ExecutionCapacityRow {
  scope: string
  key: string
  state: string
  reason: string | null
  laptop_capacity_slots: number
  fallback_healthy: boolean
  official_reserve: number
  last_transition_at: string | null
}

interface ExecutionHealth {
  capacity?: {
    global?: string
    rows?: ExecutionCapacityRow[]
  }
  queue?: {
    by_priority?: Record<string, { count: number; oldest_created_at: string | null }>
    oldest_queued_age_s?: number | null
    bounds?: Record<string, unknown>
  }
  fallback_slot?: { job_id: string; state: string } | null
  workers?: { worker_id: string; vm_role: string; compute_state: string; execution_slots: number; last_heartbeat_at: string | null }[]
  advisory?: Record<string, unknown>
}

interface Toolchain {
  toolchain_profile_id: string
  toolchain_id: string
  architecture: string
  status: string
  wall_limit_official_s: number
  wall_limit_practice_s: number
  base_image_digest_verified: boolean
}

interface IntegrityReport {
  checks: Record<string, { status: string; matches: unknown[] }>
  note: string
}

export default function Infrastructure() {
  const { user } = useAuth()
  const isAdmin = user?.role === 'admin'
  const eventsQ = useQuery({
    queryKey: ['admin-events'],
    queryFn: () => api<{ events: { id: string; name: string }[] }>('/v1/admin/events'),
    staleTime: 30_000,
  })
  const eventId = eventsQ.data?.events[0]?.id ?? null

  const healthQ = useQuery({ queryKey: ['admin-health'], queryFn: () => api<SystemHealth>('/v1/admin/system/health'), refetchInterval: 10_000, retry: false })
  const liveQ = useQuery({ queryKey: ['admin-live', eventId], queryFn: () => api<LiveOps>(`/v1/admin/events/${eventId}/live`), enabled: !!eventId, refetchInterval: 10_000, retry: false })
  const execQ = useQuery({ queryKey: ['admin-execution-health'], queryFn: () => api<ExecutionHealth>('/v1/admin/execution/health'), refetchInterval: 30_000, retry: false })
  const toolchainsQ = useQuery({ queryKey: ['admin-execution-toolchains'], queryFn: () => api<{ toolchains: Toolchain[] }>('/v1/admin/execution/toolchains'), refetchInterval: 60_000, retry: false })

  const [stepUpUntil, setStepUpUntil] = useState<number | null>(null)
  const { nowMs, elevated } = useStepUpWindow(stepUpUntil)
  const [scanBusy, setScanBusy] = useState(false)
  const [scanError, setScanError] = useState<string | null>(null)
  const [scanReport, setScanReport] = useState<IntegrityReport | null>(null)

  async function runIntegrityScan() {
    if (!isAdmin || !elevated) return
    setScanBusy(true)
    setScanError(null)
    try {
      const report = await api<IntegrityReport>('/v1/admin/integrity/scan', { method: 'POST' })
      setScanReport(report)
    } catch (err) {
      if (needsStepUp(err)) setStepUpUntil(null)
      setScanError(adminErrorText(err))
    } finally {
      setScanBusy(false)
    }
  }

  const health = healthQ.data
  const live = liveQ.data
  const exec = execQ.data
  const execDisabled = execQ.error instanceof ApiRequestError && (execQ.error.code === 'EXECUTION_DISABLED' || execQ.error.status === 503)
  const jobQueue = live?.job_queue
  const deadLetterJobs = jobQueue?.dead_letter_jobs ?? []

  return (
    <div className="stack-lg">
      <div className="admin-page-head">
        <div>
          <span className="exhibit-num">SYSTEMS</span>
          <h1 className="display admin-page-title">Infrastructure</h1>
          <p className="muted small" style={{ marginTop: 6 }}>
            Real platform health only. Job-queue depth, execution capacity and toolchains come from the API; this
            console never fabricates host metrics (CPU, RAM, network), so a blank panel means the signal does not exist.
          </p>
        </div>
        <Chip tone="ok" size="lg">live data</Chip>
      </div>

      {isAdmin && (
        <StepUpPanel
          stepUpUntil={stepUpUntil}
          onStepUp={setStepUpUntil}
          nowMs={nowMs}
          note="The anti-collusion integrity scan requires admin access and a fresh password confirmation."
        />
      )}

      <Panel title="System health" actions={<Button size="sm" onClick={() => void healthQ.refetch()}>Refresh</Button>}>
        {healthQ.isLoading && <LoadingShell label="Loading system health" />}
        {healthQ.isError && <p className="muted small">Monitoring API unreachable. No substitute values are shown.</p>}
        {health && (
          <div className="ruled">
            <KVRow k="database app" v={<StatusChip value={health.databases.app} />} mono={false} />
            <KVRow k="database gt (ground truth)" v={<StatusChip value={health.databases.gt} />} mono={false} />
            {Object.entries(health.jobs).map(([status, count]) => <KVRow key={status} k={`jobs: ${status.replaceAll('_', ' ')}`} v={String(count)} />)}
            <KVRow k="oldest queued job" v={`${health.oldest_queued_job_age_s}s`} />
            {health.outbox && <KVRow k="outbox depth" v={String(health.outbox.depth)} />}
            <KVRow k="review backlog" v={String(health.review_backlog)} />
            <KVRow k="open disputes" v={String(health.open_disputes)} />
            <KVRow k="profile" v={health.profile} />
            <KVRow k="environment" v={health.environment} />
            <KVRow k="runner" v={health.runner_enabled ? 'enabled' : 'disabled'} />
            <KVRow k="ai assessment" v={health.ai_assessment_enabled ? 'enabled' : 'disabled'} />
          </div>
        )}
      </Panel>

      <Panel title="Job queue (live ops)">
        {!eventId && <p className="muted small">No event exists yet.</p>}
        {eventId && liveQ.isLoading && <LoadingShell label="Loading live ops" />}
        {eventId && liveQ.isError && <p className="muted small">Live ops is unreachable right now.</p>}
        {jobQueue && (
          <>
            <div className="ruled">
              <KVRow k="oldest queued age" v={`${jobQueue.oldest_queued_age_s}s`} />
              <KVRow k="dead letters" v={String(jobQueue.dead_letters)} />
            </div>
            <span className="overline" style={{ display: 'block', marginTop: 12, marginBottom: 6 }}>Dead-letter jobs (latest 10)</span>
            {deadLetterJobs.length === 0 ? (
              <p className="muted small">No dead-lettered jobs.</p>
            ) : (
              <div className="table-scroll">
                <table className="table">
                  <caption className="sr-only">Dead-lettered worker jobs</caption>
                  <thead><tr><th scope="col">Job</th><th scope="col">Kind</th><th scope="col">Last error</th><th scope="col">Updated</th></tr></thead>
                  <tbody>
                    {deadLetterJobs.map((j) => (
                      <tr key={j.id}>
                        <td className="mono small">{j.id.slice(0, 13)}</td>
                        <td className="mono small">{j.kind}</td>
                        <td className="small" style={{ maxWidth: 360, wordBreak: 'break-all' }}>{j.last_error}</td>
                        <td className="mono small">{j.updated_at ? fmtDateTime(j.updated_at) : '-'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            <p className="muted small" style={{ marginTop: 8 }}>
              The worker queue has no list/requeue endpoint yet; dead-lettered jobs are surfaced here read-only. See the
              gaps spec for the missing backend work.
            </p>
            <span className="overline" style={{ display: 'block', marginTop: 12, marginBottom: 6 }}>Kill switches</span>
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              {Object.entries(live?.kill_switches ?? {}).map(([k, v]) => (
                <Chip key={k} tone={v ? 'ok' : 'warn'}>{k.replaceAll('_', ' ')}: {v ? 'on' : 'off'}</Chip>
              ))}
            </div>
          </>
        )}
      </Panel>

      <Panel title="Execution health" actions={<Button size="sm" onClick={() => void execQ.refetch()}>Refresh</Button>}>
        {execQ.isLoading && <LoadingShell label="Loading execution health" />}
        {execQ.isError && (
          <p className="muted small">
            {execDisabled
              ? 'Code execution is disabled in this deployment (ADR-010); there is no execution queue to report.'
              : 'Execution health is unreachable right now.'}
          </p>
        )}
        {exec && (
          <div className="stack" style={{ gap: 12 }}>
            {exec.capacity?.global && <div><span className="overline" style={{ display: 'block' }}>Global capacity</span><StatusChip value={exec.capacity.global} /></div>}
            {(exec.capacity?.rows ?? []).length > 0 && (
              <div className="table-scroll">
                <table className="table">
                  <caption className="sr-only">Execution capacity rows</caption>
                  <thead><tr><th scope="col">Scope</th><th scope="col">Key</th><th scope="col">State</th><th scope="col" className="num">Laptop slots</th><th scope="col" className="num">Official reserve</th><th scope="col">Fallback healthy</th></tr></thead>
                  <tbody>
                    {exec.capacity!.rows!.map((r, i) => (
                      <tr key={`${r.scope}-${r.key}-${i}`}>
                        <td className="mono small">{r.scope}</td>
                        <td className="mono small" style={{ maxWidth: 220, wordBreak: 'break-all' }}>{r.key}</td>
                        <td><StatusChip value={r.state} /></td>
                        <td className="num mono">{r.laptop_capacity_slots}</td>
                        <td className="num mono">{r.official_reserve}</td>
                        <td><Chip tone={r.fallback_healthy ? 'ok' : 'warn'}>{r.fallback_healthy ? 'yes' : 'no'}</Chip></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            {exec.queue && (
              <div className="ruled">
                <KVRow k="oldest queued age" v={exec.queue.oldest_queued_age_s != null ? `${exec.queue.oldest_queued_age_s}s` : 'n/a'} />
                {Object.entries(exec.queue.by_priority ?? {}).map(([cls, v]) => (
                  <KVRow key={cls} k={`queue ${cls}`} v={`${v.count} job${v.count === 1 ? '' : 's'}`} />
                ))}
              </div>
            )}
            {(exec.workers ?? []).length > 0 && (
              <div className="table-scroll">
                <table className="table">
                  <caption className="sr-only">Execution workers</caption>
                  <thead><tr><th scope="col">Worker</th><th scope="col">Role</th><th scope="col">State</th><th scope="col" className="num">Slots</th><th scope="col">Last heartbeat</th></tr></thead>
                  <tbody>
                    {exec.workers!.map((w) => (
                      <tr key={w.worker_id}>
                        <td className="mono small">{w.worker_id}</td>
                        <td className="mono small">{w.vm_role}</td>
                        <td><StatusChip value={w.compute_state} /></td>
                        <td className="num mono">{w.execution_slots}</td>
                        <td className="mono small">{w.last_heartbeat_at ? fmtDateTime(w.last_heartbeat_at) : 'never'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            {exec.fallback_slot && (
              <p className="muted small">Fallback slot busy: job {exec.fallback_slot.job_id.slice(0, 13)} ({exec.fallback_slot.state}).</p>
            )}
          </div>
        )}
      </Panel>

      <Panel title="Execution toolchains">
        {toolchainsQ.isLoading && <LoadingShell label="Loading toolchains" />}
        {toolchainsQ.isError && <p className="muted small">Toolchains are unreachable right now.</p>}
        {toolchainsQ.data && (toolchainsQ.data.toolchains ?? []).length === 0 && (
          <EmptyState title="No toolchains registered" note="Execution toolchain profiles appear here once registered." />
        )}
        {(toolchainsQ.data?.toolchains ?? []).length > 0 && (
          <div className="table-scroll">
            <table className="table">
              <caption className="sr-only">Execution toolchains</caption>
              <thead><tr><th scope="col">Profile</th><th scope="col">Architecture</th><th scope="col">Status</th><th scope="col" className="num">Official wall (s)</th><th scope="col" className="num">Practice wall (s)</th><th scope="col">Digest verified</th></tr></thead>
              <tbody>
                {(toolchainsQ.data?.toolchains ?? []).map((t) => (
                  <tr key={t.toolchain_profile_id}>
                    <td className="mono small">{t.toolchain_profile_id}</td>
                    <td className="mono small">{t.architecture}</td>
                    <td><StatusChip value={t.status} /></td>
                    <td className="num mono">{t.wall_limit_official_s}</td>
                    <td className="num mono">{t.wall_limit_practice_s}</td>
                    <td><Chip tone={t.base_image_digest_verified ? 'ok' : 'warn'}>{t.base_image_digest_verified ? 'yes' : 'no'}</Chip></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Panel>

      {isAdmin && (
        <Panel title="Anti-collusion integrity scan" actions={!elevated ? <StepUpGateHint /> : undefined}>
          <p className="muted small" style={{ marginTop: 0 }}>
            Three privacy-preserving checks over hashed IPs and payload hashes: same-IP logins across different teams,
            duplicate submission payloads across teams, and submissions from teams with concurrent sessions. It reports
            "no data" where a signal was never recorded.
          </p>
          <Button
            variant="primary"
            disabled={scanBusy || !elevated}
            onClick={() => void runIntegrityScan()}
          >
            {scanBusy ? 'Scanning' : 'Run integrity scan'}
          </Button>
          {scanError && <div className="field-error" role="alert" style={{ marginTop: 8 }}>{scanError}</div>}
          {scanReport && (
            <div className="ruled" style={{ marginTop: 12 }}>
              {Object.entries(scanReport.checks).map(([name, check]) => (
                <KVRow
                  key={name}
                  k={name.replaceAll('_', ' ')}
                  v={
                    <span>
                      <Chip tone={check.status === 'ok' ? 'ok' : 'warn'}>{check.status}</Chip>
                      <span className="muted small" style={{ marginLeft: 8 }}>{check.matches.length} match{check.matches.length === 1 ? '' : 'es'}</span>
                    </span>
                  }
                  mono={false}
                />
              ))}
              <p className="muted small" style={{ marginTop: 8 }}>{scanReport.note}</p>
            </div>
          )}
        </Panel>
      )}

      <p className="muted small">
        Real host metrics (CPU, RAM, disk, network) are not exposed by the platform API; the "Monitor server load" row
        in the gaps spec stays open until that backend work exists.
      </p>
    </div>
  )
}
