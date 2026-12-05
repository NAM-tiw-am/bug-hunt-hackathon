import { Chip, Panel } from '../ui/components'

export default function Privacy() {
  return (
    <div className="wrap page stack" style={{ maxWidth: 'min(100%, 800px)' }}>
      <header className="scroll-reveal" style={{ display: 'grid', gap: 10, paddingTop: 10 }}>
        <span className="exhibit-num">EX-PRIVACY</span>
        <h1 className="display" style={{ margin: 0 }}>Privacy notice</h1>
        <Chip tone="muted">v1 draft {'·'} local development deployment</Chip>
      </header>

      <Panel className="scroll-reveal" exhibit="EX-01" title="What the platform stores">
        <p>
          The platform keeps only the records the competition needs to run and to stay auditable. Accounts carry
          your email, your name as provided at registration and your role. Sessions are
          recorded with a hashed IP, the browser user agent, creation time and last-seen time; you can list and
          revoke your own sessions from the API at any time.
        </p>
        <p>
          Competition records include your team membership, the submissions you file (report text, file path, line
          range, category, flag codes), per-team score ledger entries, and any disputes you raise. Every
          privileged action on the platform writes an entry to a hash-chained audit log: actor, action, entity,
          request id, timestamp.
        </p>
        <p>
          Passwords are stored only as salted hashes. Password resets are performed by administrators; no invite,
          activation or public password-reset tokens are generated. Report content is used for scoring and review and is not published to other
          participants at any point before results are released.
        </p>
      </Panel>

      <Panel className="scroll-reveal" exhibit="EX-02" title="What the platform does not do">
        <ul style={{ margin: 0, paddingLeft: 20, display: 'grid', gap: 8 }}>
          <li>No third-party analytics, trackers or advertising of any kind.</li>
          <li>No cookies beyond the first-party, HttpOnly refresh session cookie scoped to the refresh endpoint path.</li>
          <li>No email marketing or account-activation email flow. Administrators distribute initial and reset passwords privately.</li>
          <li>No sale or sharing of data. Records stay inside the event deployment.</li>
        </ul>
      </Panel>

      <Panel className="scroll-reveal" exhibit="EX-03" title="Deployment context and retention">
        <p>
          This deployment runs as a local development instance for the Fall Back event. Database backups and CSV
          exports (results, submissions, score ledger) are controlled by the organizers. After the event is
          finalized, challenge ground truth and personal records may be retained for the dispute window and club
          record-keeping, then reduced or archived.
        </p>
        <p className="muted small">
          Questions or corrections: contact the coordinators listed in the footer. Good-faith reports about how
          this platform handles data are covered by the same safe harbor as security reports.
        </p>
      </Panel>
      <Panel className="scroll-reveal" exhibit="EX-04" title="Integrity monitoring and login events">
        <p>
          Each sign-in creates a login event with a hashed IP (truncated HMAC, not the raw address), the browser
          user agent, and timestamps. These events are recorded for anti-collusion analysis: organizers compare
          login events across teams and flag the same hashed IP appearing for members of different teams during
          the event window. You consent to this collection at first login through the rules-acceptance flow, and
          these records are retained on the same schedule as the session and security logs in the retention
          section above.
        </p>
      </Panel>

      <Panel className="scroll-reveal" exhibit="EX-05" title="Your sessions and workspace drafts">
        <p>
          You can see your own active sessions on the Account page (device, sign-in date, last-seen time) and
          revoke any of them remotely; revoking a session signs that device out immediately, and signing out
          everywhere is done by revoking each listed session.
        </p>
        <p>
          The report form you are writing is persisted locally in your browser's IndexedDB and synced as a
          server-side draft so you can continue after a refresh or a device change. Drafts hold only your report
          text and form choices - no credentials and no answer keys are stored locally on your device.
        </p>
        <p className="muted small">
          Data subject requests (access, correction, deletion, objection): contact the organizers through the published coordinator contact in the footer.
        </p>
      </Panel>
    </div>
  )
}
