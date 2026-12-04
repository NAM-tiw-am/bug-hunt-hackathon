// Evaluations: the real review and evaluation state for organizers.
//
// The previous page edited fake rounds, evaluations, questions and repositories
// in the local demo store; no backend endpoints exist for those objects, so
// they are removed rather than faked. What the platform actually exposes on
// event day is wired here instead:
//
//   GET /v1/review/queue                 review.view role-matrix action: reviewer,
//                                        organizer and admin monitor view
//                                        (claim/decide/release stay reviewer-only
//                                        in the reviewer console per DEC-6)
//   GET /v1/admin/events/{id}/live       require_organizer: submission status
//                                        counts, review backlog and per-stage
//                                        evaluation state
//
// This page is read-only by design: organizers are monitor-only on the queue;
// reviewers work claims and decisions under /review.

import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { api } from '../../lib/api'
import { useAuth } from '../../lib/auth'
import type { AdminEvent, ReviewQueueResponse, Role } from '../../lib/types'
import { fmtDateTime } from '../../lib/format'
import {
  Button,
  Chip,
  EmptyState,
  ErrorBanner,
  LoadingShell,
  Panel,
  StatusChip,
} from '../../ui/components'
import { pickDefaultEvent } from '../../admin/helpers'
import { LIVE_POLL_MS, useAdminLive } from '../../admin/useAdminLive'

const QUEUE_PAGE_SIZE = 50

export default function AdminEvaluations() {
  const { user } = useAuth()
  const eventsQ = useQuery({
    queryKey: ['admin-events'],
    queryFn: () => api<{ events: AdminEvent[] }>('/v1/admin/events'),
  })
  const [eventId, setEventId] = useState('')

  useEffect(() => {
    // R4-M2: shell-preferred default (live event, else newest) instead of
    // blind events[0]; a deliberate selection stays pinned while present.
    const next = pickDefaultEvent(eventsQ.data?.events ?? [], eventId || null)
    if (next && next.id !== eventId) setEventId(next.id)
  }, [eventsQ.data, eventId])

  return (
    <div className="stack-lg">
      <div className="admin-page-head">
        <div>
          <span className="exhibit-num">COMPETITION</span>
          <h1 className="display admin-page-title">Evaluations</h1>
          <p className="muted small" style={{ marginTop: 6, maxWidth: '72ch' }}>
            Review queue and evaluation pipeline state, read from the server. Claiming and deciding happens in the
            reviewer console; organizers and admins monitor here.
          </p>
        </div>
      </div>

      <ReviewQueueSection role={user?.role ?? null} />

      <div className="field" style={{ width: 360, maxWidth: '100%' }}>
        <label className="field-label" htmlFor="evaluations-event">Event</label>
        <div className="select-wrap">
          <select id="evaluations-event" className="select" value={eventId} onChange={(e) => setEventId(e.target.value)}>
            <option value="">Select event</option>
            {(eventsQ.data?.events ?? []).map((e) => (
              <option key={e.id} value={e.id}>{e.name} ({e.status})</option>
            ))}
          </select>
        </div>
      </div>
      {eventsQ.isLoading && <LoadingShell label="Loading events" />}
      {eventsQ.isError && <ErrorBanner error={eventsQ.error} onRetry={() => void eventsQ.refetch()} />}
      {eventsQ.data && eventsQ.data.events.length === 0 && (
        <EmptyState title="No events yet" note="Create an event under live operations to see its pipeline state." />
      )}

      {eventId && <PipelineSection eventId={eventId} />}
    </div>
  )
}

/* ---------- review queue (monitor view) ---------- */

export function ReviewQueueSection({ role }: { role: Role | null }) {
  // PDF-NIT-17: the /admin route guard admits organizer and admin only
  // (App.tsx RequireRole), so a reviewer never reaches this section through
  // the admin shell. The branch stays as defense-in-depth because the section
  // is exported and review.view does allow reviewers on the queue.
  const canView = role === 'organizer' || role === 'admin' || role === 'reviewer'
  const [statusFilter, setStatusFilter] = useState('')
  const [cursor, setCursor] = useState<string | null>(null)

  // review.view allows reviewer, organizer and admin; the section stays
  // fail-closed until the role is known and no queue request fires otherwise.
  const q = useQuery({
    queryKey: ['admin-review-queue', statusFilter, cursor],
    queryFn: () => {
      const params = new URLSearchParams()
      if (statusFilter) params.set('status', statusFilter)
      if (cursor) params.set('cursor', cursor)
      params.set('limit', String(QUEUE_PAGE_SIZE))
      return api<ReviewQueueResponse>(`/v1/review/queue?${params.toString()}`)
    },
    refetchInterval: 15_000,
    enabled: canView,
  })

  if (!canView) return null

  const items = q.data?.items ?? []
  const total = q.data?.total ?? 0

  return (
    <Panel
      title="Review queue"
      actions={
        // Round 3, nit 11: a <div> wrapper - the previous <span> illegally
        // nested the block-level .select-wrap div inside an inline element.
        <div style={{ display: 'inline-flex', gap: 8, alignItems: 'center' }}>
          <div className="select-wrap">
            <select className="select" aria-label="Filter queue by status" value={statusFilter} onChange={(e) => { setStatusFilter(e.target.value); setCursor(null) }}>
              <option value="">Open and claimed</option>
              <option value="open">Open</option>
              <option value="claimed">Claimed</option>
              <option value="decided">Decided</option>
            </select>
          </div>
          <Chip tone="signal">{`auto-refresh ${LIVE_POLL_MS / 1000}s`}</Chip>
        </div>
      }
    >
      <p className="muted small" style={{ marginTop: 0 }}>
        Reviewers claim and decide these items in the <Link to="/review">reviewer console</Link>; this desk is a
        monitor view with no claim or decision controls. Submission ids shown here feed the supported rescore
        operation on the scoreboard page.
      </p>
      {q.isLoading && <LoadingShell label="Loading review queue" />}
      {q.isError && <ErrorBanner error={q.error} onRetry={() => void q.refetch()} />}
      {q.data && items.length === 0 && (
        <EmptyState title="No items in the queue" note="Submissions pending human review appear here." />
      )}
      {items.length > 0 && (
        <div className="table-scroll">
          <table className="table">
            <caption className="sr-only">Review queue items</caption>
            <thead>
              <tr>
                <th scope="col">Submission</th>
                <th scope="col">Kind</th>
                <th scope="col">File</th>
                <th scope="col">Category</th>
                <th scope="col">Received</th>
                <th scope="col" className="num">Priority</th>
                <th scope="col">Status</th>
              </tr>
            </thead>
            <tbody>
              {items.map((it) => (
                <tr key={it.review_item_id}>
                  <td>
                    <div style={{ fontWeight: 600 }}>{it.title}</div>
                    <div className="muted small mono" style={{ wordBreak: 'break-all' }}>{it.submission_id}</div>
                  </td>
                  <td className="small">{it.kind.replaceAll('_', ' ')}</td>
                  <td className="mono small">
                    {it.file_path ?? '-'}
                    {it.line_range[0] !== null && `:${it.line_range[0]}`}
                  </td>
                  <td className="small">{it.category ?? '-'}</td>
                  <td className="mono small">{fmtDateTime(it.received_at)}</td>
                  <td className="num mono">{it.priority}</td>
                  <td>
                    <StatusChip value={it.status} />
                    {it.claimed_by_me && <Chip tone="info">claimed by you</Chip>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {q.data && (
        <div style={{ display: 'flex', gap: 8, alignItems: 'center', marginTop: 10, flexWrap: 'wrap' }}>
          <span className="muted small">Showing {items.length} of {total}</span>
          {q.data.next_cursor && (
            <Button size="sm" disabled={q.isFetching} onClick={() => setCursor(q.data?.next_cursor ?? null)}>
              {q.isFetching ? 'Loading' : 'Next page'}
            </Button>
          )}
          {cursor && (
            <Button size="sm" onClick={() => setCursor(null)}>Back to first page</Button>
          )}
        </div>
      )}
    </Panel>
  )
}

/* ---------- evaluation pipeline state ---------- */

export function PipelineSection({ eventId }: { eventId: string }) {
  // PDF-MIN-15: shared observer hook instead of an inline useQuery
  // declaration of the same ['admin-live', eventId] cache entry.
  const q = useAdminLive(eventId, 15_000)

  if (q.isLoading) return <LoadingShell label="Loading pipeline state" />
  if (q.isError) return <ErrorBanner error={q.error} onRetry={() => void q.refetch()} />
  const live = q.data
  if (!live) return null

  const counts = Object.entries(live.submission_counts)

  return (
    <Panel title="Evaluation pipeline" actions={<Chip tone="signal" size="lg">{`auto-refresh ${LIVE_POLL_MS / 1000}s`}</Chip>}>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: 12, marginBottom: 14 }}>
        <div className="panel-2" style={{ padding: 12 }}>
          <span className="overline" style={{ display: 'block' }}>Review backlog</span>
          <span className="mono" style={{ fontSize: 22, color: live.review_backlog > 10 ? 'var(--warn)' : 'var(--paper)' }}>{live.review_backlog}</span>
          <div className="muted small">open items</div>
        </div>
        <div className="panel-2" style={{ padding: 12 }}>
          <span className="overline" style={{ display: 'block' }}>Teams</span>
          <span className="mono" style={{ fontSize: 22 }}>{live.teams}</span>
        </div>
        <div className="panel-2" style={{ padding: 12 }}>
          <span className="overline" style={{ display: 'block' }}>Submissions</span>
          <span className="mono" style={{ fontSize: 22 }}>
            {Object.values(live.submission_counts).reduce((a, b) => a + b, 0)}
          </span>
          <div className="muted small">all statuses</div>
        </div>
      </div>

      <span className="overline" style={{ display: 'block', marginBottom: 6 }}>Submission status counts</span>
      <div className="ruled" style={{ marginBottom: 14 }}>
        {counts.length === 0 && <p className="muted small" style={{ padding: '8px 0' }}>No submissions recorded for this event yet.</p>}
        {counts.map(([status, count]) => (
          <div key={status} className="kv-row">
            <span className="small">{status.replaceAll('_', ' ')}</span>
            <span className="mono small">{count}</span>
          </div>
        ))}
      </div>

      <span className="overline" style={{ display: 'block', marginBottom: 6 }}>Stages</span>
      <div className="ruled">
        {live.stages.length === 0 && <p className="muted small" style={{ padding: '8px 0' }}>No stages configured.</p>}
        {live.stages.map((s) => (
          <div key={s.id} className="kv-row">
            <span style={{ display: 'inline-flex', gap: 8, alignItems: 'center' }}>
              <span className="small">{s.name}</span>
              <StatusChip value={s.status} />
            </span>
            <span className="muted small mono">
              {s.results_published_at ? `published ${fmtDateTime(s.results_published_at)}` : 'unpublished'}
            </span>
          </div>
        ))}
      </div>
    </Panel>
  )
}
