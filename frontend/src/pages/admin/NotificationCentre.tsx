import { useEffect, useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api } from '../../lib/api'
import type { AuditEntry } from '../../lib/types'
import { Panel, Button, Chip, EmptyState } from '../../ui/components'
import { fmtDateTime } from '../../lib/format'
import {
  loadReadAnnouncementIds,
  markAllAnnouncementsRead,
  markAnnouncementRead,
  useStaffAnnouncements,
  type StaffAnnouncement,
} from '../../admin/useStaffAnnouncements'

const SEVERITIES = ['info', 'warning', 'critical'] as const

function sevTone(s: string): 'info' | 'warn' | 'danger' {
  if (s === 'critical') return 'danger'
  if (s === 'warning') return 'warn'
  return 'info'
}

export default function NotificationCentre() {
  const [tab, setTab] = useState<'announcements' | 'audit'>('announcements')
  return (
    <div className="stack-lg">
      <div className="admin-page-head">
        <div>
          <span className="exhibit-num">ALERTS</span>
          <h1 className="display admin-page-title">Notification Centre</h1>
          <p className="muted small" style={{ marginTop: 6 }}>
            Staff announcements published from live operations, plus the audit trail of staff activity. Announcements
            follow the event selected in this console (including events still being prepared, before go-live);
            read-state is kept locally in this browser.
          </p>
        </div>
      </div>
      <div className="tabs" role="tablist">
        <button role="tab" aria-selected={tab === 'announcements'} className={`tab ${tab === 'announcements' ? 'active' : ''}`} onClick={() => setTab('announcements')}>Announcements</button>
        <button role="tab" aria-selected={tab === 'audit'} className={`tab ${tab === 'audit' ? 'active' : ''}`} onClick={() => setTab('audit')}>Audit activity</button>
      </div>
      {tab === 'announcements' && <AnnouncementsTab />}
      {tab === 'audit' && <AuditTab />}
    </div>
  )
}

function AnnouncementsTab() {
  const announcementsQ = useStaffAnnouncements(50)
  const [readIds, setReadIds] = useState<Set<string>>(() => loadReadAnnouncementIds())
  const [severity, setSeverity] = useState('')
  const [unreadOnly, setUnreadOnly] = useState(false)

  // Refresh the read set when the feed loads so unread counts reflect every
  // browser tab marking items read.
  useEffect(() => {
    setReadIds(loadReadAnnouncementIds())
  }, [announcementsQ.data])

  const announcements = announcementsQ.data?.announcements ?? []
  const rows = useMemo(() => {
    let r: StaffAnnouncement[] = [...announcements]
    if (severity) r = r.filter((a) => a.severity === severity)
    if (unreadOnly) r = r.filter((a) => !readIds.has(a.id))
    return r
  }, [announcements, severity, unreadOnly, readIds])
  const unread = announcements.filter((a) => !readIds.has(a.id)).length

  function markRead(id: string) {
    markAnnouncementRead(id)
    setReadIds((prev) => new Set(prev).add(id))
  }

  return (
    <Panel title="Announcements" actions={<Button onClick={() => { markAllAnnouncementsRead(announcements.map((a) => a.id)); setReadIds(new Set(announcements.map((a) => a.id))) }}>Mark all read</Button>}>
      <div className="admin-toolbar">
        <div className="select-wrap"><select className="select" aria-label="Filter by severity" value={severity} onChange={(e) => setSeverity(e.target.value)}><option value="">All severities</option>{SEVERITIES.map((s) => <option key={s} value={s}>{s}</option>)}</select></div>
        <label className="checkbox-row"><input type="checkbox" checked={unreadOnly} onChange={(e) => setUnreadOnly(e.target.checked)} /><span>Unread only</span></label>
        <span className="muted small">{unread} unread</span>
      </div>
      {announcementsQ.isLoading && <p className="muted small">Loading announcements.</p>}
      {announcementsQ.isError && <p className="muted small">Announcements are unavailable right now; retry shortly.</p>}
      {!announcementsQ.isLoading && !announcementsQ.isError && rows.length === 0 && (
        severity || unreadOnly ? (
          <EmptyState title="No announcements match" note="Adjust the filters, or publish one from Live Operations." />
        ) : (
          <EmptyState title="No announcements published yet" note="Publish one from Live Operations; it appears here for every signed-in console immediately, including before the event goes live." />
        )
      )}
      {rows.length > 0 && (
        <div className="ruled">
          {rows.map((a) => (
            <div key={a.id} className={`feed-item ${readIds.has(a.id) ? '' : 'unread'}`} style={{ borderBottom: '1px solid var(--line)' }}>
              <span className="feed-meta">
                {fmtDateTime(a.created_at)} <Chip tone={sevTone(a.severity)}>{a.severity}</Chip> <Chip tone="muted">{a.audience}</Chip>
                {!readIds.has(a.id) && <Chip tone="signal">unread</Chip>}
              </span>
              <span style={{ fontWeight: 600 }}>{a.author}</span>
              <span className="muted small">{a.body}</span>
              <span style={{ display: 'inline-flex', gap: 8, marginTop: 6 }}>
                {!readIds.has(a.id) && <Button size="sm" onClick={() => markRead(a.id)}>Mark read</Button>}
              </span>
            </div>
          ))}
        </div>
      )}
      {announcementsQ.data?.next_cursor && (
        <p className="muted small" style={{ marginTop: 10 }}>More announcements exist than the latest 50 shown here.</p>
      )}
    </Panel>
  )
}

function AuditTab() {
  const [actionFilter, setActionFilter] = useState('')
  // The fetch window is fixed at 200 rows (inside the server's 500 cap) and
  // the display limit below is pure client-side state, so it must stay out
  // of the query key: keying on it gave every "Show more" click a fresh
  // cache entry that refetched the identical URL.
  const [visible, setVisible] = useState(50)
  const q = useQuery({
    queryKey: ['admin-audit', 'centre', actionFilter],
    queryFn: () =>
      api<{ entries: AuditEntry[]; next_cursor: string | null; total: number }>(
        `/v1/admin/audit?limit=200${actionFilter.trim() ? `&action=${encodeURIComponent(actionFilter.trim())}` : ''}`,
      ),
    refetchInterval: 30_000,
  })
  const rows = q.data?.entries ?? []

  return (
    <Panel title="Audit activity" actions={<Chip tone="signal" size="lg">auto-refresh 30s</Chip>}>
      <div className="admin-toolbar">
        <input
          className="input"
          style={{ width: 240 }}
          placeholder="Exact action filter, e.g. scoring.manual_adjustment"
          aria-label="Filter audit activity by action"
          value={actionFilter}
          onChange={(e) => setActionFilter(e.target.value)}
        />
      </div>
      {q.isLoading && <p className="muted small">Loading audit log.</p>}
      {q.isError && <p className="muted small">The audit log is unavailable right now; retry shortly.</p>}
      {q.data && rows.length === 0 && (
        <EmptyState title="No audit entries" note="Privileged staff actions append entries here in newest-first order." />
      )}
      {rows.length > 0 && (
        <div className="table-scroll">
          <table className="table">
            <caption className="sr-only">Audit entries, newest first</caption>
            <thead><tr><th scope="col">Seq</th><th scope="col">Time</th><th scope="col">Actor</th><th scope="col">Action</th><th scope="col">Entity</th><th scope="col">Details</th></tr></thead>
            <tbody>
              {rows.slice(0, visible).map((e) => (
                <tr key={e.seq}>
                  <td className="mono small">{e.seq}</td>
                  <td className="mono small">{fmtDateTime(e.ts)}</td>
                  <td className="mono small">{e.actor_role}</td>
                  <td className="mono small" style={{ color: 'var(--signal)' }}>{e.action}</td>
                  <td className="mono small" style={{ maxWidth: 200, wordBreak: 'break-all' }}>{e.entity_type}:{e.entity_id ? e.entity_id.slice(0, 13) : '-'}</td>
                  <td className="small" style={{ maxWidth: 320, wordBreak: 'break-all' }}>{typeof e.details === 'string' ? e.details : e.details ? JSON.stringify(e.details) : '-'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {rows.length > visible && (
        <div style={{ marginTop: 10 }}>
          <Button size="sm" onClick={() => setVisible((l) => Math.min(rows.length, l + 50))}>Show more</Button>
        </div>
      )}
    </Panel>
  )
}
