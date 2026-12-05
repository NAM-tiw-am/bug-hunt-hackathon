import { useEffect, useState } from 'react'
import { Link, NavLink, useNavigate } from 'react-router-dom'
import type { ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api } from '../lib/api'
import { useAuth } from '../lib/auth'
import { Wordmark } from '../components/chrome'
import { Button, Chip } from '../ui/components'
import { ToastProvider } from './ui'
import { BellIcon, ClipboardCheckIcon, GridIcon, IncidentIcon, KeyIcon, LogoutIcon, MenuIcon, ServerIcon, SlidersIcon, TrophyIcon, UsersIcon } from './icons'
import { SettingsIcon as GearIcon, ShieldIcon, SidequestIcon } from '../ui/icons'
import { fmtDateTime } from '../lib/format'
import { loadReadAnnouncementIds, markAllAnnouncementsRead, markAnnouncementRead, useStaffAnnouncements, type StaffAnnouncement } from './useStaffAnnouncements'
import { SelectedEventErrorBanner, SelectedEventProvider, useSelectedEvent } from './SelectedEvent'
import './admin.css'

interface NavItem {
  to: string
  label: string
  end?: boolean
  icon: (props: { size?: number }) => ReactNode
}

const NAV: NavItem[] = [
  { to: '/admin', label: 'Overview', end: true, icon: GridIcon },
  { to: '/admin/participants', label: 'Participants', icon: UsersIcon },
  { to: '/admin/evaluations', label: 'Evaluations', icon: ClipboardCheckIcon },
  { to: '/admin/scoreboard', label: 'Scoreboard', icon: TrophyIcon },
  { to: '/admin/malpractice', label: 'Malpractice & Activity', icon: IncidentIcon },
  { to: '/admin/infrastructure', label: 'Infrastructure', icon: ServerIcon },
  { to: '/admin/event-config', label: 'Setup', icon: SlidersIcon },
  { to: '/admin/admins', label: 'Staff Accounts', icon: KeyIcon },
]

const OPERATIONS_NAV: NavItem[] = [
  { to: '/admin/operations', label: 'Live Operations', icon: ShieldIcon },
  { to: '/admin/challenges', label: 'Challenge Tools', icon: ClipboardCheckIcon },
  { to: '/admin/sidequest', label: 'Side Quest', icon: SidequestIcon },
  { to: '/admin/notifications', label: 'Notification Centre', icon: BellIcon },
]

// REM-002 Wave 4: ground-truth authoring surfaces (bugs/flags) are staff-only
// routes served by the staff artifact (src/StaffApp.tsx). The nav entries stay
// in this staff-only shell, never in the shared participant chrome.
const GROUND_TRUTH_NAV: NavItem[] = [
  { to: '/admin/ground-truth-bugs', label: 'Ground-truth bugs', icon: ClipboardCheckIcon },
  { to: '/admin/ground-truth-flags', label: 'Ground-truth flags', icon: KeyIcon },
]

const EVENT_TONE: Record<string, 'info' | 'ok' | 'signal' | 'warn' | 'muted'> = {
  draft: 'info',
  configured: 'info',
  ready: 'ok',
  live: 'signal',
  closed: 'warn',
  finalized: 'muted',
  archived: 'muted',
}

// One-time cleanup: the pre-wiring console persisted a mock workspace under
// this key. Every real page now reads the API, so any stale local copy must
// never come back, even in a browser that visited the old build.
const LEGACY_WORKSPACE_KEY = 'bhctf.admin.workspace.v1'

function purgeLegacyWorkspace(): void {
  try {
    window.localStorage.removeItem(LEGACY_WORKSPACE_KEY)
  } catch {
    // storage unavailable: nothing to purge
  }
}

function NotificationsBell() {
  const announcementsQ = useStaffAnnouncements(30)
  const [open, setOpen] = useState(false)
  // Initialize from the persisted read-state so the badge agrees with the
  // Notification Centre across mounts; re-sync when the feed loads.
  const [readIds, setReadIds] = useState<Set<string>>(() => loadReadAnnouncementIds())
  useEffect(() => {
    setReadIds(loadReadAnnouncementIds())
  }, [announcementsQ.data])
  const announcements = announcementsQ.data?.announcements ?? []
  const unread = announcements.filter((a) => !readIds.has(a.id)).length

  function toggleRead(item: StaffAnnouncement) {
    markAnnouncementRead(item.id)
    setReadIds((prev) => new Set(prev).add(item.id))
  }

  return (
    <div className="notif-anchor">
      <button type="button" className="btn btn-sm" aria-label={`Announcements, ${unread} unread`} aria-expanded={open} onClick={() => setOpen((o) => !o)}>
        <BellIcon size={16} />
        {unread > 0 && <span className="badge-count">{unread}</span>}
      </button>
      {open && (
        <div className="notif-panel" role="dialog" aria-label="Announcements">
          <div className="panel-head">
            <span className="overline-strong">Announcements</span>
            <Button
              size="sm"
              onClick={() => {
                markAllAnnouncementsRead(announcements.map((a) => a.id))
                setReadIds(new Set(announcements.map((a) => a.id)))
              }}
            >
              Mark all read
            </Button>
          </div>
          {announcementsQ.isLoading && <div className="feed-item muted small">Loading announcements.</div>}
          {announcementsQ.isError && <div className="feed-item muted small">Announcements are unavailable right now.</div>}
          {!announcementsQ.isLoading && !announcementsQ.isError && announcements.length === 0 && <div className="feed-item muted small">No announcements published yet.</div>}
          {announcements.slice(0, 30).map((a) => (
            <div key={a.id} className={`feed-item ${readIds.has(a.id) ? '' : 'unread'}`}>
              <button
                type="button"
                style={{ background: 'none', border: 0, padding: 0, textAlign: 'left', color: 'inherit', font: 'inherit', cursor: 'pointer' }}
                onClick={() => toggleRead(a)}
              >
                <span className="feed-meta">
                  {a.severity} {'·'} {fmtDateTime(a.created_at)} {'·'} {a.audience}
                </span>
                <span style={{ display: 'block', fontWeight: 600 }}>{a.author}</span>
                <span className="muted small" style={{ display: 'block' }}>{a.body}</span>
              </button>
            </div>
          ))}
          <div className="feed-item">
            <Link to="/admin/notifications" onClick={() => setOpen(false)} className="small">Open notification centre</Link>
          </div>
        </div>
      )}
    </div>
  )
}

function ShellInner({ children }: { children: ReactNode }) {
  const { user, logout } = useAuth()
  const navigate = useNavigate()
  const [navOpen, setNavOpen] = useState(false)

  useEffect(purgeLegacyWorkspace, [])

  // Header context comes from the shared selected event (F2): the chip, the
  // name and the incident badge all follow the event the organizer picked on
  // Malpractice/Scoreboard (or in the sidebar picker below), defaulting to
  // the live event instead of "the first seeded event". The badge (F3) never
  // counts a newest-100 window: the server counts each open status across the
  // whole event and the shell sums the two totals. Event-list failures remain
  // visible and retryable instead of being presented as an empty event set.
  const { events, event, eventId, setEventId, isLoading: eventsLoading, isError: eventsError } = useSelectedEvent()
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
  const openIncidents = (newIncidentsQ.data?.total ?? 0) + (reviewIncidentsQ.data?.total ?? 0)

  const eventTone = event ? EVENT_TONE[event.status] ?? 'muted' : 'muted'

  async function signOut() {
    await logout()
    // REM-002 Wave 4: the staff artifact has no /login (participant sign-in)
    // route; sign out lands on the staff login page.
    navigate('/admin/login', { replace: true })
  }

  return (
    <div className={`admin-shell ${navOpen ? 'nav-open' : ''}`}>
      <aside className="admin-sidebar" aria-label="Admin navigation">
        <div className="admin-brand">
          <Wordmark to="/admin" />
        </div>
        <div style={{ padding: '4px 8px 8px' }}>
          <span className="overline" style={{ display: 'block', marginBottom: 6 }}>Event</span>
          {event ? (
            <>
              <span className={`chip chip-tone-${eventTone}`} title="Overall competition status">{event.status}</span>
              <div className="muted small" style={{ marginTop: 6 }}>{event.name} {'·'} {event.slug}</div>
              {events.length > 1 && (
                <div className="select-wrap" style={{ marginTop: 8 }}>
                  <select className="select" aria-label="Select event for this console" value={eventId} onChange={(e) => setEventId(e.target.value)}>
                    {events.map((e) => <option key={e.id} value={e.id}>{e.name} ({e.status})</option>)}
                  </select>
                </div>
              )}
            </>
          ) : (
            <span className="muted small">{eventsError ? 'Unavailable' : eventsLoading ? 'Loading' : 'No event yet'}</span>
          )}
        </div>
        <nav className="admin-nav" aria-label="Sections">
          <span className="admin-nav-section">Control</span>
          {NAV.map((item) => {
            const Icon = item.icon
            return (
              <NavLink key={item.to} to={item.to} end={item.end} className={({ isActive }) => `admin-nav-link ${isActive ? 'active' : ''}`} onClick={() => setNavOpen(false)}>
                <Icon size={17} />
                <span>{item.label}</span>
                {item.to === '/admin/malpractice' && openIncidents > 0 && <span className="badge-count">{openIncidents}</span>}
              </NavLink>
            )
          })}
          <span className="admin-nav-section">Platform</span>
          {OPERATIONS_NAV.map((item) => {
            const Icon = item.icon
            return (
              <NavLink key={item.to} to={item.to} className={({ isActive }) => `admin-nav-link ${isActive ? 'active' : ''}`} onClick={() => setNavOpen(false)}>
                <Icon size={17} />
                <span>{item.label}</span>
              </NavLink>
            )
          })}
          <span className="admin-nav-section">Ground truth</span>
          {GROUND_TRUTH_NAV.map((item) => {
            const Icon = item.icon
            return (
              <NavLink key={item.to} to={item.to} className={({ isActive }) => `admin-nav-link ${isActive ? 'active' : ''}`} onClick={() => setNavOpen(false)}>
                <Icon size={17} />
                <span>{item.label}</span>
              </NavLink>
            )
          })}
        </nav>
        <div style={{ marginTop: 'auto', padding: '12px 8px 4px', borderTop: '1px solid var(--line)' }}>
          <span className="overline" style={{ display: 'block', marginBottom: 6 }}>Signed in</span>
          <div className="small" style={{ wordBreak: 'break-word' }}>{user?.email ?? 'admin'}</div>
          <div className="muted small mono">{user?.role ?? 'admin'}</div>
          <Button size="sm" style={{ marginTop: 10 }} onClick={() => void signOut()}>
            <LogoutIcon size={14} /> Sign out
          </Button>
        </div>
      </aside>

      <div className="admin-main">
        <header className="admin-topbar">
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 10 }}>
            <span className="sidebar-toggle"><Button size="sm" ariaLabel="Toggle navigation" onClick={() => setNavOpen((o) => !o)}><MenuIcon size={16} /></Button></span>
            <span className="overline-strong">Bug Hunt CTF {'·'} Admin</span>
          </span>
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            {event && <Chip tone={eventTone} size="lg">{event.status}</Chip>}
            <NotificationsBell />
            <Link to="/admin/event-config" className="btn btn-sm"><GearIcon size={14} /> Setup</Link>
          </span>
        </header>
        <main className="admin-content" id="main"><SelectedEventErrorBanner />{children}</main>
      </div>
    </div>
  )
}

export function AdminShell({ children }: { children: ReactNode }) {
  return (
    <ToastProvider>
      <SelectedEventProvider>
        <ShellInner>{children}</ShellInner>
      </SelectedEventProvider>
    </ToastProvider>
  )
}
