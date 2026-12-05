import { Route, Routes, Navigate, Outlet } from 'react-router-dom'
import { RequireRole } from './components/chrome'
import { ReviewConsoleShell } from './staff/chrome'
import ErrorBoundary from './components/ErrorBoundary'
import NotFound from './pages/NotFound'
import ReviewQueue from './pages/review/Queue'
import ReviewItem from './pages/review/ItemDetail'
import AdminDashboard from './pages/admin/Dashboard'
import AdminChallengeTools from './pages/admin/ChallengesTabs'
import { AdminShell } from './admin/AdminShell'
import AdminOverview from './pages/admin/Overview'
import AdminParticipants from './pages/admin/Participants'
import AdminEvaluations from './pages/admin/Evaluations'
import AdminScoreboard from './pages/admin/Scoreboard'
import AdminMalpractice from './pages/admin/Malpractice'
import AdminInfrastructure from './pages/admin/Infrastructure'
import AdminSetup from './pages/admin/Setup'
import AdminAccounts from './pages/admin/AdminAccounts'
import AdminNotificationCentre from './pages/admin/NotificationCentre'
import AdminSidequestEditor from './pages/admin/SidequestEditor'
import AdminGroundTruthBugs from './pages/admin/GroundTruthBugs'
import AdminGroundTruthFlags from './pages/admin/GroundTruthFlags'
import AdminLogin from './pages/admin/AdminLogin'

// REM-002 Wave 4 (spec §4.8): the STAFF artifact (admin.html entry,
// dist/staff). Admin + reviewer surfaces only; this module and everything
// it imports are excluded from the public participant build by construction
// (two entries, no lazy chunks); scripts/check_participant_bundle.sh proves
// it in CI. Unauthenticated staff land on /admin/login, never on the
// participant sign-in page.
export default function StaffApp() {
  return (
    <ErrorBoundary>
      <Routes>
      {/* Staff origin root: the admin console is the default surface. */}
      <Route path="/" element={<Navigate to="/admin" replace />} />

      {/* Reviewer console */}
      <Route
        path="/review"
        element={
          <RequireRole roles={['reviewer']} loginPath="/admin/login">
            <ReviewConsoleShell>
              <Routes>
                <Route index element={<ReviewQueue />} />
                <Route path="items/:itemId" element={<ReviewItem />} />
              </Routes>
            </ReviewConsoleShell>
          </RequireRole>
        }
      />

      {/* Staff authentication: single shared staff login entry point. Password
          resets have no self-service page: an authorized admin resets another
          admin from the step-up-protected roster operation (AUD-001, PR #67). */}
      <Route path="/admin/login" element={<AdminLogin />} />

      {/* Organizer / admin console with persistent sidebar */}
      <Route
        path="/admin"
        element={
          <RequireRole roles={['organizer', 'admin']} loginPath="/admin/login">
            <AdminShell>
              <Outlet />
            </AdminShell>
          </RequireRole>
        }
      >
        <Route index element={<AdminOverview />} />
        <Route path="participants" element={<AdminParticipants />} />
        <Route path="evaluations" element={<AdminEvaluations />} />
        <Route path="scoreboard" element={<AdminScoreboard />} />
        <Route path="malpractice" element={<AdminMalpractice />} />
        <Route path="infrastructure" element={<AdminInfrastructure />} />
        <Route path="event-config" element={<AdminSetup />} />
        <Route path="admins" element={<AdminAccounts />} />
        <Route path="notifications" element={<AdminNotificationCentre />} />
        <Route path="operations" element={<AdminDashboard />} />
        <Route path="challenges" element={<AdminChallengeTools />} />
        {/* ADM-GAP-06D: structured side-quest authoring with versioned revisions */}
        <Route path="sidequest" element={<AdminSidequestEditor />} />
        {/* Ground-truth authoring (REM-002): staff-only surfaces; challenge
            answer-key bugs/flags behind step-up + sealed-version rules. They
            live ONLY in this artifact; the participant build cannot reach
            them. */}
        <Route path="ground-truth-bugs" element={<AdminGroundTruthBugs />} />
        <Route path="ground-truth-flags" element={<AdminGroundTruthFlags />} />
      </Route>

      <Route path="*" element={<NotFound />} />
    </Routes>
    </ErrorBoundary>
  )
}
