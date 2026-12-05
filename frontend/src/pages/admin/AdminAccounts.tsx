import { useState } from 'react'
import { useInfiniteQuery, useQueryClient } from '@tanstack/react-query'
import { api, ApiRequestError } from '../../lib/api'
import { fmtDateTime } from '../../lib/format'
import { Panel, Button, Field, Chip, EmptyState, ErrorBanner, LoadingShell } from '../../ui/components'
import { ConfirmDialog } from '../../admin/ui'
import { useAuth } from '../../lib/auth'
import { adminErrorText, needsStepUp, StepUpGateHint, StepUpPanel, useStepUpWindow } from '../../components/StepUp'

interface StaffSession {
  id: string
  created_at: string
  last_seen_at: string
  device: string
}

interface StaffUser {
  id: string
  email: string
  name: string
  role: string
  created_at: string
  last_login_at: string | null
  active_sessions: number
  sessions: StaffSession[]
}

type StaffRole = 'reviewer' | 'organizer' | 'admin'

/** Shown inside admin dialogs when the five-minute step-up window lapsed while
 * the dialog was open: the confirm button is disabled until the admin closes
 * the dialog and re-confirms their password, which is not obvious from the
 * disabled button alone. */
function StepUpLapsedHint() {
  return (
    <p className="muted small" style={{ margin: 0, marginTop: 10 }}>
      Your identity confirmation lapsed while this dialog was open. Close it, confirm your password again, then retry
      the action.
    </p>
  )
}

/**
 * Staff directory on the real GET /v1/admin/users endpoint. Staff registration
 * moved here from the Participants page (it is staff administration, not
 * roster work); password resets reuse the admin password-reset endpoint with
 * its step-up gate; session revocation uses the admin session-revoke endpoint.
 */
export default function AdminAccounts() {
  const { user } = useAuth()
  const queryClient = useQueryClient()
  const isAdmin = user?.role === 'admin'
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [stepUpUntil, setStepUpUntil] = useState<number | null>(null)
  const { nowMs, elevated } = useStepUpWindow(stepUpUntil)

  const [staffForm, setStaffForm] = useState<{ email: string; name: string; role: StaffRole; password: string }>({
    email: '',
    name: '',
    role: 'reviewer',
    password: '',
  })
  const [resetFor, setResetFor] = useState<StaffUser | null>(null)
  const [resetPasswordValue, setResetPasswordValue] = useState('')
  const [revokeSession, setRevokeSession] = useState<StaffSession | null>(null)

  // Directory pagination (F6 review): walk the offset pages with "load more"
  // instead of a hardcoded limit=200, so a directory bigger than one page
  // stays reachable. Polling refetches the loaded pages (console scale).
  const usersQ = useInfiniteQuery({
    queryKey: ['admin-users', 'staff'],
    queryFn: ({ pageParam }) =>
      api<{ users: StaffUser[]; total: number }>(`/v1/admin/users?role=staff&limit=50&offset=${pageParam}`),
    initialPageParam: 0,
    getNextPageParam: (last, allPages) => {
      const loaded = allPages.reduce((n, p) => n + p.users.length, 0)
      return loaded < last.total ? loaded : undefined
    },
    refetchInterval: 30_000,
    retry: false,
  })
  const staff = usersQ.data?.pages.flatMap((p) => p.users) ?? []
  const staffTotal = usersQ.data?.pages[usersQ.data.pages.length - 1]?.total ?? 0
  // The API returns each account's 10 newest sessions with the true
  // active_sessions count; surface accounts whose older sessions are not listed.
  const sessionTruncated = staff.filter((u) => u.active_sessions > u.sessions.length)

  function clearMessages() {
    setError(null)
    setNotice(null)
  }

  function showError(err: unknown) {
    if (needsStepUp(err)) setStepUpUntil(null)
    setError(err instanceof ApiRequestError ? adminErrorText(err) : 'The operation failed. Please retry.')
  }

  async function registerStaff(e: React.FormEvent) {
    e.preventDefault()
    // Same live re-check as the other privileged handlers on this page: this
    // is a <form>, so a stale render can still accept an Enter-key implicit
    // submission while a request is in flight, and the five-minute step-up
    // window can lapse between the render and the submit. The submit button
    // disables on the same terms; this guard keeps the wire silent if a
    // submit slips through a stale render (the API still enforces
    // authorization independently).
    if (!isAdmin || !elevated || busy) return
    setBusy(true)
    clearMessages()
    try {
      await api('/v1/auth/register', {
        method: 'POST',
        body: {
          email: staffForm.email.trim().toLowerCase(),
          name: staffForm.name.trim(),
          role: staffForm.role,
          password: staffForm.password,
        },
      })
      setNotice(`Registered ${staffForm.role} account for ${staffForm.email.trim().toLowerCase()}. Deliver the administrator-assigned password privately.`)
      setStaffForm({ email: '', name: '', role: 'reviewer', password: '' })
      await queryClient.invalidateQueries({ queryKey: ['admin-users'] })
    } catch (err) {
      showError(err)
    } finally {
      setBusy(false)
    }
  }

  async function resetPassword() {
    if (!isAdmin || !elevated || busy || !resetFor || resetPasswordValue.length < 12) return
    setBusy(true)
    clearMessages()
    try {
      await api(`/v1/admin/users/${resetFor.id}/password-reset`, { method: 'POST', body: { password: resetPasswordValue } })
      setNotice(
        `Password reset for ${resetFor.email}. All previous sessions and refresh tokens were revoked. Deliver the new password in person or through an organization-approved authenticated one-to-one channel, never in email or a public/team chat.`,
      )
      setResetFor(null)
      setResetPasswordValue('')
      await queryClient.invalidateQueries({ queryKey: ['admin-users'] })
    } catch (err) {
      showError(err)
    } finally {
      setBusy(false)
    }
  }

  async function revoke() {
    // Same live re-check as the other privileged handlers on this page: the
    // five-minute step-up window can lapse while the confirmation dialog is
    // open, and a second click while the request is in flight must not
    // re-send. The dialog's confirm button disables on the same terms; this
    // guard keeps the wire silent if a click slips through a stale render
    // (the API still enforces authorization independently).
    if (!isAdmin || !elevated || busy || !revokeSession) return
    setBusy(true)
    clearMessages()
    try {
      await api(`/v1/admin/sessions/${revokeSession.id}/revoke`, { method: 'POST' })
      setNotice(`Revoked the session of ${revokeSession.device ? `${revokeSession.device.slice(0, 40)} at ` : ''}${fmtDateTime(revokeSession.last_seen_at)}.`)
      setRevokeSession(null)
      await queryClient.invalidateQueries({ queryKey: ['admin-users'] })
    } catch (err) {
      showError(err)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="stack-lg">
      <div className="admin-page-head">
        <div>
          <span className="exhibit-num">ACCESS</span>
          <h1 className="display admin-page-title">Staff Accounts</h1>
          <p className="muted small" style={{ marginTop: 6, maxWidth: '74ch' }}>
            Real staff directory from the platform: reviewer, organizer and admin accounts with their last login and
            active sessions. Only administrators can register staff, reset passwords (which revokes every session) or
            revoke a lost session; each action requires a fresh password confirmation.
          </p>
        </div>
      </div>

      {isAdmin ? (
        <StepUpPanel
          stepUpUntil={stepUpUntil}
          onStepUp={setStepUpUntil}
          nowMs={nowMs}
          note="Staff registration, password resets and session revocation require a fresh admin password confirmation, valid for five minutes."
        />
      ) : (
        <p className="muted small">The directory is read-only for organizers; mutations are admin-only.</p>
      )}

      {error && <div className="banner banner-tone-danger" role="alert">{error}</div>}
      {notice && <div className="banner banner-tone-ok" role="status">{notice}</div>}

      {isAdmin && (
        <Panel exhibit="01" title="Register staff account" actions={!elevated ? <StepUpGateHint /> : undefined}>
          <form onSubmit={registerStaff} className="grid-2">
            <Field label="Email address" htmlFor="staff-email" required>
              <input id="staff-email" className="input" type="email" autoComplete="off" required value={staffForm.email} onChange={(e) => setStaffForm({ ...staffForm, email: e.target.value })} />
            </Field>
            <Field label="Name" htmlFor="staff-name" required>
              <input id="staff-name" className="input" minLength={2} maxLength={160} required value={staffForm.name} onChange={(e) => setStaffForm({ ...staffForm, name: e.target.value })} />
            </Field>
            <Field label="Role" htmlFor="staff-role" required>
              <select id="staff-role" className="select" value={staffForm.role} onChange={(e) => setStaffForm({ ...staffForm, role: e.target.value as StaffRole })}>
                <option value="reviewer">Reviewer</option>
                <option value="organizer">Organizer</option>
                <option value="admin">Administrator</option>
              </select>
            </Field>
            <Field label="Initial password" htmlFor="staff-password" required>
              <input id="staff-password" className="input" type="password" autoComplete="new-password" minLength={12} maxLength={200} required value={staffForm.password} onChange={(e) => setStaffForm({ ...staffForm, password: e.target.value })} />
            </Field>
            <div className="stack" style={{ gridColumn: '1 / -1' }}>
              <Button type="submit" variant="primary" disabled={busy || !elevated || staffForm.name.trim().length < 2 || staffForm.password.length < 12 || !staffForm.email}>
                Register staff account
              </Button>
              <p className="muted small">Only administrators can create reviewer, organizer and admin accounts. The password is assigned here and cannot be claimed by the account holder.</p>
            </div>
          </form>
        </Panel>
      )}

      <Panel exhibit="02" title="Directory">
        {usersQ.isLoading && <LoadingShell label="Loading staff directory" />}
        {usersQ.isError && <ErrorBanner error={usersQ.error} onRetry={() => void usersQ.refetch()} />}
        {usersQ.data && staff.length === 0 && <EmptyState title="No staff accounts" note="Register the first reviewer or organizer above." />}
        {usersQ.data && staff.length > 0 && (
          <div className="table-scroll">
            <table className="table">
              <caption className="sr-only">Staff accounts, {staffTotal} total</caption>
              <thead><tr><th scope="col">Name</th><th scope="col">Email</th><th scope="col">Role</th><th scope="col">Created</th><th scope="col">Last login</th><th scope="col">Actions</th></tr></thead>
              <tbody>
                {staff.map((a) => (
                  <tr key={a.id}>
                    <td style={{ fontWeight: 600 }}>{a.name}</td>
                    <td className="small">{a.email}</td>
                    <td><Chip tone="info">{a.role}</Chip></td>
                    <td className="mono small">{fmtDateTime(a.created_at)}</td>
                    <td className="mono small">{a.last_login_at ? fmtDateTime(a.last_login_at) : 'never'}</td>
                    <td>
                      {isAdmin && (
                        <Button size="sm" disabled={!elevated || busy} onClick={() => { setResetFor(a); setResetPasswordValue('') }}>
                          Reset password
                        </Button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {usersQ.data && (
          <div style={{ marginTop: 8, display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
            <p className="muted small" style={{ margin: 0 }}>
              {staff.length} of {staffTotal} staff account{staffTotal === 1 ? '' : 's'}. Participants are managed on the
              Participants page, not here.
            </p>
            {usersQ.hasNextPage && (
              <Button size="sm" disabled={usersQ.isFetchingNextPage} onClick={() => void usersQ.fetchNextPage()}>
                {usersQ.isFetchingNextPage ? 'Loading' : 'Load more staff accounts'}
              </Button>
            )}
          </div>
        )}
      </Panel>

      {staff.some((u) => u.sessions.length > 0) && (
        <Panel exhibit="03" title="Active staff sessions">
          <div className="ruled" style={{ maxHeight: 320, overflowY: 'auto' }}>
            {staff.flatMap((u) =>
              u.sessions.map((s) => (
                <div key={s.id} className="kv-row" style={{ alignItems: 'center' }}>
                  <span className="small">
                    <span style={{ fontWeight: 600 }}>{u.name}</span>
                    <span className="muted small mono" style={{ display: 'block' }}>
                      {s.device || 'unknown device'} {'·'} seen {fmtDateTime(s.last_seen_at)}
                    </span>
                  </span>
                  {isAdmin ? (
                    <Button size="sm" variant="danger" disabled={!elevated || busy} onClick={() => setRevokeSession(s)}>
                      Revoke
                    </Button>
                  ) : (
                    <Chip tone="muted">admin-only action</Chip>
                  )}
                </div>
              )),
            )}
          </div>
          <p className="muted small" style={{ marginTop: 8 }}>
            Revoking a session kills its access token and refresh-token family; the account itself stays active. The
            action is audited. Each account shows its 10 newest sessions.
            {sessionTruncated.length > 0 && (
              <>
                {' '}
                {sessionTruncated.map((u) => `${u.name} (+${u.active_sessions - u.sessions.length} older)`).join(', ')}{' '}
                {sessionTruncated.length === 1 ? 'has' : 'have'} more active sessions than listed; a password reset
                revokes every session at once.
              </>
            )}
          </p>
        </Panel>
      )}

      {resetFor && (
        <ConfirmDialog
          title={`Reset password for ${resetFor.email}`}
          danger
          confirmLabel="Apply reset"
          confirmDisabled={!isAdmin || !elevated || resetPasswordValue.length < 12 || busy}
          message="Set a new password now. All of the account's sessions and refresh tokens are revoked immediately."
          onCancel={() => setResetFor(null)}
          onConfirm={() => void resetPassword()}
        >
          {isAdmin && !elevated && <StepUpLapsedHint />}
          <div className="field" style={{ marginTop: 10 }}>
            <label className="field-label" htmlFor="staff-reset-pw">New password (12+ characters)</label>
            <input
              id="staff-reset-pw"
              className="input mono-input"
              type="password"
              autoComplete="new-password"
              minLength={12}
              maxLength={200}
              value={resetPasswordValue}
              onChange={(e) => setResetPasswordValue(e.target.value)}
            />
            {resetPasswordValue.length > 0 && resetPasswordValue.length < 12 && (
              <p className="muted small" style={{ margin: 0 }}>Enter at least 12 characters to apply the reset.</p>
            )}
          </div>
        </ConfirmDialog>
      )}

      {revokeSession && (
        <ConfirmDialog
          title="Revoke staff session"
          danger
          confirmLabel="Revoke session"
          confirmDisabled={!isAdmin || !elevated || busy}
          message={`Revoke the session last seen ${fmtDateTime(revokeSession.last_seen_at)} (${revokeSession.device || 'unknown device'})? The holder must sign in again.`}
          onCancel={() => setRevokeSession(null)}
          onConfirm={() => void revoke()}
        >
          {isAdmin && !elevated && <StepUpLapsedHint />}
        </ConfirmDialog>
      )}
    </div>
  )
}
