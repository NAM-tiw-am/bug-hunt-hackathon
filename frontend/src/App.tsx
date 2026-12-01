import { useEffect } from 'react'
import { Route, Routes, Navigate, Outlet } from 'react-router-dom'
import { PublicLayout, RequireRole, ConsoleShell } from './components/chrome'
import ErrorBoundary from './components/ErrorBoundary'
import { submitFromOutbox } from './lib/api-levels'
import Landing from './pages/Landing'
import Rules from './pages/Rules'
import Privacy from './pages/Privacy'
import Terms from './pages/Terms'
import Login from './pages/Login'
import NotFound from './pages/NotFound'
import EventDetails from './pages/EventDetails'
import LevelExplain from './pages/participant/LevelExplain'
import LevelRules from './pages/participant/LevelRules'
import LevelGuide from './pages/participant/LevelGuide'
import LevelKnowMore from './pages/participant/LevelKnowMore'
import LevelWorkspace from './pages/participant/LevelWorkspace'
import Submissions from './pages/participant/Submissions'
import SubmissionDetail from './pages/participant/SubmissionDetail'
import Results from './pages/participant/Results'
import Leaderboard from './pages/participant/Leaderboard'
import Account from './pages/participant/Account'
import ReviewQueue from './pages/review/Queue'
import ReviewItem from './pages/review/ItemDetail'
import AdminDashboard from './pages/admin/Dashboard'
import AdminChallenges from './pages/admin/Challenges'
import { AdminShell } from './admin/AdminShell'
import AdminOverview from './pages/admin/Overview'
import AdminParticipantsTeams from './pages/admin/ParticipantsTeams'
import AdminEvaluations from './pages/admin/Evaluations'
import AdminScoreboard from './pages/admin/Scoreboard'
import AdminMalpractice from './pages/admin/Malpractice'
import AdminInfrastructure from './pages/admin/Infrastructure'
import AdminEventConfig from './pages/admin/EventConfig'
import AdminAccounts from './pages/admin/AdminAccounts'
import AdminNotificationCentre from './pages/admin/NotificationCentre'
import AdminLogin from './pages/admin/AdminLogin'
import AdminPasswordReset from './pages/admin/AdminPasswordReset'
import Dashboard from './pages/participant/Dashboard'
import ArenaApp from './arena/ArenaApp'
import { DEMO_MODE } from './arena/config'

function AdminResetWrapper() {
  return <AdminPasswordReset />
}

export default function App() {
  // REM-030: drain the offline submission outbox when the connection returns
  // (and once at startup if already online); replays keep their idempotency
  // keys so the server records each submission at most once.
  useEffect(() => {
    if (!navigator.onLine) return
    void submitFromOutbox().catch(() => undefined)
    const onOnline = () => {
      void submitFromOutbox().catch(() => undefined)
    }
    window.addEventListener('online', onOnline)
    return () => window.removeEventListener('online', onOnline)
  }, [])

  return (
    <ErrorBoundary>
      <Routes>
      {/* Public case file */}
      <Route element={<PublicLayout />}>
        <Route path="/" element={<Landing />} />
        <Route path="/event" element={<EventDetails />} />
        <Route path="/rules" element={<Rules />} />
        <Route path="/privacy" element={<Privacy />} />
        <Route path="/terms" element={<Terms />} />
      </Route>

      <Route path="/login" element={<Login />} />

      {/* Participant arena prototype: demo builds only (VITE_ARENA_DEMO
          explicitly true, e.g. via .env.development). The flag FAILS CLOSED -
          unset means off - so no build path that misses the dotenv files can
          ever ship sample data to real participants. It is a self-contained
          UI on a swappable mock provider. */}
      {DEMO_MODE && <Route path="/arena/*" element={<ArenaApp />} />}

      {/* Participant four-level experience */}
      <Route
        path="/dashboard"
        element={
          <RequireRole roles={['participant']}>
            {DEMO_MODE ? (
              <Navigate to="/arena/overview" replace />
            ) : (
              <ConsoleShell area="/app">
                <Dashboard />
              </ConsoleShell>
            )}
          </RequireRole>
        }
      />

      {/* Level workspace: own chrome, guarded by RequireRole + the page-level
          server-derived guard. */}
      <Route
        path="/level/:levelNo/run"
        element={
          <RequireRole roles={['participant']}>
            <LevelWorkspace />
          </RequireRole>
        }
      />

      {/* Level routes: guards inside each page redirect to the server's
          current node; guards are UX only, the backend re-checks everything. */}
      <Route
        path="/level/:levelNo"
        element={
          <RequireRole roles={['participant']}>
            <ConsoleShell area="/app">
              <Routes>
                <Route path="explain" element={<LevelExplain />} />
                <Route path="rules" element={<LevelRules />} />
                <Route path="guide" element={<LevelGuide />} />
                <Route path="repo/:optionKey" element={<LevelKnowMore />} />
              </Routes>
            </ConsoleShell>
          </RequireRole>
        }
      />

      {/* Participant console: v1 compatibility routes. The Lobby and the v1
          single-round workspace are superseded by the four-level flow; their
          URLs redirect to the dashboard (or the arena in demo builds). */}
      <Route
        path="/app"
        element={
          <RequireRole roles={['participant']}>
            <ConsoleShell area="/app">
              <Routes>
                <Route index element={<Navigate to={DEMO_MODE ? '/arena/overview' : '/dashboard'} replace />} />
                <Route
                  path="workspace"
                  element={<Navigate to={DEMO_MODE ? '/arena/overview' : '/dashboard'} replace />}
                />
                <Route path="submissions" element={<Submissions />} />
                <Route path="submissions/:submissionId" element={<SubmissionDetail />} />
                <Route path="results" element={<Results />} />
                <Route path="leaderboard" element={<Leaderboard />} />
                <Route path="account" element={<Account />} />
              </Routes>
            </ConsoleShell>
          </RequireRole>
        }
      />

      {/* Reviewer console */}
      <Route
        path="/review"
        element={
          <RequireRole roles={['reviewer']}>
            <ConsoleShell area="/review">
              <Routes>
                <Route index element={<ReviewQueue />} />
                <Route path="items/:itemId" element={<ReviewItem />} />
              </Routes>
            </ConsoleShell>
          </RequireRole>
        }
      />

      {/* Admin authentication: single shared admin login entry point */}
      <Route path="/admin/login" element={<AdminLogin />} />

      {/* Password reset works without email and without an existing session */}
      <Route path="/admin/admins/reset" element={<AdminResetWrapper />} />

      {/* Organizer / admin console with persistent sidebar */}
      <Route
        path="/admin"
        element={
          <RequireRole roles={['organizer', 'admin']}>
            <AdminShell>
              <Outlet />
            </AdminShell>
          </RequireRole>
        }
      >
        <Route index element={<AdminOverview />} />
        <Route path="participants" element={<AdminParticipantsTeams />} />
        <Route path="evaluations" element={<AdminEvaluations />} />
        <Route path="scoreboard" element={<AdminScoreboard />} />
        <Route path="malpractice" element={<AdminMalpractice />} />
        <Route path="infrastructure" element={<AdminInfrastructure />} />
        <Route path="event-config" element={<AdminEventConfig />} />
        <Route path="admins" element={<AdminAccounts />} />
        <Route path="notifications" element={<AdminNotificationCentre />} />
        <Route path="operations" element={<AdminDashboard />} />
        <Route path="challenges" element={<AdminChallenges />} />
      </Route>

      <Route path="*" element={<NotFound />} />
    </Routes>
    </ErrorBoundary>
  )
}
