import { Link, useNavigate } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { api } from '../../lib/api'
import type { AuditEntry, LiveOps, ReadinessItem, SystemHealth } from '../../lib/types'
import { Panel, Chip, Button, StatusChip, EmptyState } from '../../ui/components'
import { FlagIcon, ClockIcon } from '../../ui/icons'
import { fmtDateTime } from '../../lib/format'
import { StatTile } from '../../admin/ui'
import { PlusIcon } from '../../admin/icons'
import { useSelectedEvent } from '../../admin/SelectedEvent'

const EVENT_TONE: Record<string, 'ok' | 'warn' | 'signal' | 'info' | 'muted'> = {
  draft: 'info',
  configured: 'info',
  ready: 'ok',
  live: 'signal',
  closed: 'warn',
  finalized: 'muted',
  archived: 'muted',
}

/**
 * Overview reads only the platform API. The old local-store metrics
 * (participants, rounds, evaluations, sample activity) moved to their real
 * surfaces: the roster lives on Participants, stages on Setup, challenge
 * content on Challenge Tools, and the audit trail below replaces the mock
 * activity feed.
 */
export default function Overview() {
  const navigate = useNavigate()
  // Event context (F2): the header chip and every event-scoped tile follow
  // the same selected event as the shell and the sidebar picker, instead of
  // implicitly reading "the first event returned".
  const { event, eventId, events, isLoading: eventsLoading, isError: eventsError } = useSelectedEvent()

  const liveQ = useQuery({
    queryKey: ['admin-live', eventId],
    queryFn: () => api<LiveOps>(`/v1/admin/events/${eventId}/live`),
    enabled: !!eventId,
    refetchInterval: 15_000,
    retry: false,
  })
  const readinessQ = useQuery({
    queryKey: ['admin-readiness', eventId],
    queryFn: () => api<{ items: ReadinessItem[] }>(`/v1/admin/events/${eventId}/readiness`),
    enabled: !!eventId,
  })
  // Open incidents (F3): like the shell badge, read the server's per-status
  // totals instead of counting a newest-100 window client-side, so the tile
  // stays correct exactly when the incident feed is busiest.
  const newIncidentsQ = useQuery({
    queryKey: ['admin-shell-open-incidents', eventId, 'new'],
    queryFn: () => api<{ total: number }>(`/v1/admin/events/${eventId}/incidents?status=new&limit=1&offset=0`),
    enabled: !!eventId,
    refetchInterval: 30_000,
    retry: false,
  })
  const reviewIncidentsQ = useQuery({
    queryKey: ['admin-shell-open-incidents', eventId, 'under_review'],
    queryFn: () => api<{ total: number }>(`/v1/admin/events/${eventId}/incidents?status=under_review&limit=1&offset=0`),
    enabled: !!eventId,
    refetchInterval: 30_000,
    retry: false,
  })
  const auditQ = useQuery({
    queryKey: ['admin-audit', 'overview', 12],
    queryFn: () => api<{ entries: AuditEntry[] }>('/v1/admin/audit?limit=12'),
    refetchInterval: 20_000,
  })
  const healthQ = useQuery({
    queryKey: ['admin-health'],
    queryFn: () => api<SystemHealth>('/v1/admin/system/health'),
    refetchInterval: 10_000,
    retry: false,
  })

  const live = liveQ.data
  const stages = live?.stages ?? []
  const activeStage = stages.find((s) => s.status === 'active' || s.status === 'paused') ?? null
  const readinessItems = readinessQ.data?.items ?? []
  const unchecked = readinessItems.filter((i) => i.state === 'unchecked').length
  const openIncidents = (newIncidentsQ.data?.total ?? 0) + (reviewIncidentsQ.data?.total ?? 0)
  const serverHealthy = healthQ.data ? healthQ.data.databases.app === 'ok' || healthQ.data.databases.app === 'up' : null
  const auditEntries = auditQ.data?.entries ?? []

  return (
    <div className="stack-lg">
      <div className="admin-page-head">
        <div>
          <span className="exhibit-num">OPERATIONS / OVERVIEW</span>
          <h1 className="display admin-page-title">{event ? `${event.name} control room` : 'Admin control room'}</h1>
          <p className="muted small" style={{ marginTop: 6, maxWidth: '70ch' }}>
            {event
              ? `${event.slug}. Caps ${event.max_participants} participants / ${event.max_teams} teams. Timezone ${event.timezone}. Rules v${event.rules_version}, config v${event.config_version}.`
              : 'No event exists yet; create one under Live Operations.'}
          </p>
        </div>
        {event && <span className={`chip chip-lg chip-tone-${EVENT_TONE[event.status] ?? 'muted'}`} style={{ fontSize: 13 }}>{event.status}</span>}
      </div>

      <div className="stat-grid">
        <StatTile label="Teams in event" value={live ? live.teams : '...'} sub={live ? 'registered teams' : 'from live ops'} />
        <StatTile label="Participants online" value={live ? live.participants_online_estimate : '...'} tone="ok" sub="accounts in teams" />
        <StatTile label="Stages" value={stages.length} sub={activeStage ? `active: ${activeStage.name}` : 'none active'} />
        <StatTile label="Review backlog" value={live ? live.review_backlog : '...'} tone={live && live.review_backlog > 10 ? 'warn' : 'ok'} sub="open or claimed items" />
        <StatTile label="Oldest queued job" value={live ? `${live.job_queue.oldest_queued_age_s}s` : '...'} sub={live ? `dead letters: ${live.job_queue.dead_letters}` : 'worker queue'} />
        <StatTile label="Open incidents" value={openIncidents} tone={openIncidents > 0 ? 'warn' : 'ok'} sub="new + under review" />
        <StatTile label="Readiness" value={readinessItems.length === 0 ? '...' : unchecked === 0 ? 'all checked' : `${unchecked} unchecked`} tone={unchecked > 0 ? 'warn' : 'ok'} sub="go-live gate" />
        <StatTile
          label="Server health"
          value={healthQ.isLoading ? '...' : healthQ.isError ? 'unknown' : serverHealthy ? 'Operational' : 'Check'}
          tone={healthQ.isError ? 'muted' : serverHealthy ? 'ok' : 'warn'}
          sub={healthQ.isError ? 'monitoring API unreachable' : 'from /v1/admin/system/health'}
        />
      </div>

      {event && (
        <Panel title="Event status" actions={<Link to="/admin/operations" className="btn btn-sm">Manage lifecycle</Link>}>
          <div className="ruled">
            <div className="kv-row"><span className="kv-key">Status</span><span className="kv-val"><StatusChip value={event.status} /></span></div>
            <div className="kv-row"><span className="kv-key">Starts</span><span className="kv-val mono">{event.starts_at ? fmtDateTime(event.starts_at) : 'not set'}</span></div>
            <div className="kv-row"><span className="kv-key">Ends</span><span className="kv-val mono">{event.ends_at ? fmtDateTime(event.ends_at) : 'not set'}</span></div>
            <div className="kv-row"><span className="kv-key">Databases</span><span className="kv-val" style={{ display: 'inline-flex', gap: 6 }}>{live ? <><StatusChip value={live.health.database_app} /><StatusChip value={live.health.database_gt} /></> : '...'}</span></div>
          </div>
        </Panel>
      )}

      <div className="two-col">
        <Panel title="Recent staff activity" actions={<Chip tone="signal" size="lg">audit trail</Chip>}>
          <div className="ruled" style={{ maxHeight: 460, overflowY: 'auto' }}>
            {auditQ.isLoading && <p className="muted small">Loading audit trail.</p>}
            {auditQ.isError && <p className="muted small">The audit trail is unavailable right now.</p>}
            {auditQ.data && auditEntries.length === 0 && <p className="muted small">No staff actions recorded yet.</p>}
            {auditEntries.map((a) => (
              <div key={a.seq} className="activity-row">
                <span className="mono small muted">{fmtDateTime(a.ts)}</span>
                <span>
                  <span className="mono small" style={{ color: 'var(--signal)' }}>{a.action}</span>{' '}
                  <span>{a.entity_type}:{a.entity_id ? a.entity_id.slice(0, 13) : '-'}</span>{' '}
                  <span className="muted small" style={{ display: 'block' }}>by {a.actor_role} {'·'} seq {a.seq}</span>
                </span>
              </div>
            ))}
          </div>
          <p className="muted small" style={{ marginTop: 8 }}>
            <Link to="/admin/notifications">Open the notification centre</Link> for the full audit view.
          </p>
        </Panel>

        <div className="stack">
          <Panel title="Quick actions">
            <div style={{ display: 'grid', gap: 8 }}>
              <Button onClick={() => navigate('/admin/participants')}><PlusIcon size={15} /> Register participants and staff</Button>
              <Button onClick={() => navigate('/admin/event-config')}><PlusIcon size={15} /> Stages, teams and configuration</Button>
              <Button onClick={() => navigate('/admin/challenges')}><PlusIcon size={15} /> Challenge tools</Button>
              <Button onClick={() => navigate('/admin/scoreboard')}><PlusIcon size={15} /> Scoreboard and adjustments</Button>
              <Button variant="primary" onClick={() => navigate('/admin/operations')}><FlagIcon size={15} /> Open live monitoring</Button>
            </div>
          </Panel>

          <Panel title="Server status">
            {healthQ.isLoading && <p className="muted small">Loading</p>}
            {healthQ.isError && <p className="muted small">Monitoring API unreachable. See the Infrastructure page.</p>}
            {healthQ.data && (
              <div className="ruled">
                <div className="kv-row"><span className="kv-key">database app</span><span className="kv-val"><StatusChip value={healthQ.data.databases.app} /></span></div>
                <div className="kv-row"><span className="kv-key">database gt</span><span className="kv-val"><StatusChip value={healthQ.data.databases.gt} /></span></div>
                <div className="kv-row"><span className="kv-key">environment</span><span className="kv-val">{healthQ.data.environment}</span></div>
                <div className="kv-row"><span className="kv-key">runner</span><span className="kv-val">{healthQ.data.runner_enabled ? 'enabled' : 'disabled'}</span></div>
              </div>
            )}
            <div style={{ marginTop: 10 }}>
              <Link to="/admin/infrastructure" className="btn btn-sm"><ClockIcon size={13} /> Infrastructure detail</Link>
            </div>
          </Panel>
        </div>
      </div>

      {!event && !eventsLoading && !eventsError && events.length === 0 && (
        <EmptyState title="No event yet" note="Create the event record under Live Operations; every other console section operates on one event." />
      )}
    </div>
  )
}
