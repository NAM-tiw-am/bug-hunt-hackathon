// Bounded pre-defined command runner panel (v3.6 sections 10.0, 10.1, 10.5).
//
// Shipped execution-plane flow (routers/execution.py + execution/practice.py):
//   1. GET  /v1/execution/challenges/{challenge_version_id}/commands  (allowlist)
//   2. POST /v1/execution/sessions {workspace_id, level_no}           (ONE context)
//   3. POST /v1/execution/sessions/lease {session_id}                 (300 s lease)
//   4. POST /v1/execution/practice {session_id, challenge_version_id,
//                                   command_key, lease_token}         (202 queued)
//   5. GET  /v1/execution/practice/{job_id}  -> {job_id, status, exit_code,
//                                               output, output_truncated}
//      (status is already the participant vocabulary: accepted -> completed,
//       timed_out / non-zero exit -> failed, mapped server-side)
//   6. POST /v1/execution/practice/{job_id}/cancel                    (§10.4)
//
// The command selector is populated ONLY from the server's per-challenge
// allowlist; the API validates allowlist membership again server-side. Output
// renders as PLAIN TEXT nodes, or through the repository's safe markdown
// renderer when the server says the output is markdown — never as HTML. There
// is no terminal emulator here: output arrives through this capped panel.
// Degrade-to-local applies only while the network is genuinely absent
// (navigator.onLine === false); a backend rejection is surfaced, never faked.

import { useCallback, useEffect, useState } from 'react'
import type { JSX } from 'react'
import {
  admitExecutionSession,
  cancelPracticeJob,
  commandKeyOf,
  commandLabelOf,
  commandPreviewOf,
  dispatchPracticeCommand,
  fetchPracticeJob,
  fetchWorkspaceCommands,
  issueSessionLease,
  mapParticipantJobStatus,
} from '../../../lib/workspace-api'
import type { PracticeJobStatus, WorkspaceCommandSpec } from '../../../lib/workspace-api'
import {
  applyJobPoll,
  initialJobView,
  isCommandJobStatus,
  jobStatusTone,
  shouldPollJob,
} from '../../../lib/workspace-sync/command-job'
import type { CommandJobView } from '../../../lib/workspace-sync/command-job'
import { PlainMarkdown } from '../../../ui/components'
import { Button, Chip, EmptyState } from '../../../ui/components'

const POLL_ACTIVE_MS = 2000

/** Narrow a practice status payload into the panel view (five statuses only). */
function toJobView(next: PracticeJobStatus, degraded: boolean): CommandJobView | null {
  if (!isCommandJobStatus(next.status)) return null
  return {
    job_id: next.job_id,
    status: next.status,
    queue_position: null,
    degraded,
    output: next.output,
    output_format: 'text',
    truncated: next.output_truncated,
    exit_code: next.exit_code,
    error: null,
  }
}

export function CommandPanel(props: {
  workspaceId: string | null
  /** Editable level number (server-owned); command contexts run on 3-4. */
  levelNo: number
  /** The challenge version the allowlist + dispatch are keyed to. */
  challengeVersionId: string | null
  /** Server-published allowlist; null = not loaded yet, [] = none published. */
  allowedCommands: WorkspaceCommandSpec[] | null
  /** Commands disabled entirely (read-only levels: disabled in UI and API). */
  disabled: boolean
  /** True while the runner path is degraded (banner + honest chips). */
  degraded: boolean
}): JSX.Element {
  const { workspaceId, levelNo, challengeVersionId, allowedCommands, disabled, degraded } = props

  const [commands, setCommands] = useState<WorkspaceCommandSpec[] | null>(allowedCommands)
  const [selectedKey, setSelectedKey] = useState<string>('')
  const [job, setJob] = useState<CommandJobView | null>(null)
  const [dispatching, setDispatching] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [offline, setOffline] = useState(typeof navigator !== 'undefined' ? navigator.onLine === false : false)

  // Degrade to local ONLY on genuine network absence; recovery is automatic.
  useEffect(() => {
    const up = (): void => setOffline(false)
    const down = (): void => setOffline(true)
    window.addEventListener('online', up)
    window.addEventListener('offline', down)
    return () => {
      window.removeEventListener('online', up)
      window.removeEventListener('offline', down)
    }
  }, [])

  const canUseRunner = workspaceId !== null && challengeVersionId !== null && levelNo >= 3

  // When the server allowlist arrives via props, adopt it; otherwise fetch it
  // from the shipped execution allowlist endpoint (keyed by challenge version).
  useEffect(() => {
    if (allowedCommands !== null) {
      setCommands(allowedCommands)
      return
    }
    if (!canUseRunner) return
    let cancelled = false
    void fetchWorkspaceCommands(challengeVersionId as string)
      .then((res) => {
        if (!cancelled) {
          setCommands(res.commands)
          if (res.commands.length > 0) setSelectedKey((current) => current || commandKeyOf(res.commands[0]))
        }
      })
      .catch(() => {
        if (!cancelled) setCommands([])
      })
    return () => {
      cancelled = true
    }
  }, [allowedCommands, canUseRunner, challengeVersionId])

  useEffect(() => {
    if (commands && commands.length > 0 && !selectedKey) setSelectedKey(commandKeyOf(commands[0]))
  }, [commands, selectedKey])

  // Poll while a job is queued/running; the pure transition helpers decide
  // when a terminal status stops the poller.
  const jobStatus = job?.status
  const jobId = job?.job_id
  useEffect(() => {
    if (!jobId || jobStatus === undefined || !shouldPollJob(jobStatus)) return
    const target = jobId
    const tick = (): void => {
      void fetchPracticeJob(target)
        .then((next) => {
          const status = mapParticipantJobStatus(next.status)
          const view = toJobView({ ...next, status }, degraded)
          if (view) setJob((current) => applyJobPoll(current, view))
        })
        .catch((err: unknown) => {
          if (typeof navigator !== 'undefined' && navigator.onLine === false) setOffline(true)
          setError(err instanceof Error ? err.message : 'Could not refresh job status')
        })
    }
    const timer = window.setInterval(tick, POLL_ACTIVE_MS)
    return () => window.clearInterval(timer)
  }, [jobId, jobStatus, degraded])

  const cancelJob = useCallback((): void => {
    if (!jobId || dispatching) return
    void cancelPracticeJob(jobId)
      .then((res) => {
        if (!res.cancelled) setError(res.reason ? `Could not cancel: ${res.reason}` : null)
      })
      .catch((err: unknown) => {
        setError(err instanceof Error ? err.message : 'Could not cancel the job')
      })
  }, [jobId, dispatching])

  // Shipped dispatch flow: admit the session context once, take a short-lived
  // session lease per dispatch, then queue the practice command.
  const runCommand = useCallback((): void => {
    if (!workspaceId || !selectedKey || !challengeVersionId || disabled || dispatching) return
    setDispatching(true)
    setError(null)
    const finalize = (err: unknown): void => {
      if (err) setError(err instanceof Error ? err.message : 'The runner rejected this command.')
      setDispatching(false)
    }
    void admitExecutionSession(workspaceId, levelNo)
      .then((session) => {
        if (!session?.session_id) throw new Error('The runner did not admit a command context.')
        return issueSessionLease(session.session_id).then((lease) => ({
          session_id: session.session_id,
          lease_token: lease.lease_token,
        }))
      })
      .then(({ session_id, lease_token }) =>
        dispatchPracticeCommand({
          session_id,
          challenge_version_id: challengeVersionId,
          command_key: selectedKey,
          lease_token,
        }),
      )
      .then((dispatched) => {
        const status = mapParticipantJobStatus(dispatched.status)
        setJob(initialJobView({ job_id: dispatched.job_id, status, queue_position: null, degraded }))
        setDispatching(false)
      })
      .catch((err: unknown) => {
        if (typeof navigator !== 'undefined' && navigator.onLine === false) setOffline(true)
        finalize(err)
      })
  }, [workspaceId, selectedKey, challengeVersionId, levelNo, disabled, dispatching, degraded])

  if (disabled || !canUseRunner) {
    return (
      <EmptyState
        title="Commands are unavailable here"
        note={
          workspaceId === null || levelNo < 3
            ? 'This level has no editable workspace; practice runs open with the editable levels.'
            : 'The challenge version is not linked yet, so the command allowlist cannot be loaded.'
        }
      />
    )
  }

  const selectedSpec = commands?.find((c) => commandKeyOf(c) === selectedKey)

  return (
    <div className="stack" style={{ gap: 8 }} aria-label="Bounded command runner">
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
        <label className="small" htmlFor="ws-command-select">
          Approved command
        </label>
        <select
          id="ws-command-select"
          value={selectedKey}
          onChange={(e) => setSelectedKey(e.target.value)}
          disabled={!commands || commands.length === 0}
          style={{ maxWidth: '100%' }}
        >
          {!commands && <option value="">Loading allowlist…</option>}
          {commands && commands.length === 0 && <option value="">No approved commands published</option>}
          {commands?.map((command) => (
            <option key={commandKeyOf(command)} value={commandKeyOf(command)}>
              {commandLabelOf(command)}
            </option>
          ))}
        </select>
        <Button size="sm" variant="primary" onClick={runCommand} disabled={offline || !selectedKey || dispatching || !commands || commands.length === 0}>
          {dispatching ? 'Dispatching…' : 'Run'}
        </Button>
        {job && shouldPollJob(job.status) && (
          <Button size="sm" onClick={cancelJob}>
            Cancel
          </Button>
        )}
        {degraded && (
          <Chip tone="warn" title="The isolated runner is answering slowly; jobs may queue longer than usual.">
            runner degraded
          </Chip>
        )}
        {offline && <Chip tone="warn" title="No network connection; commands resume when the connection returns.">offline</Chip>}
      </div>

      {selectedSpec && commandPreviewOf(selectedSpec) && (
        <span className="small muted">{`Runs: ${commandPreviewOf(selectedSpec)}`}</span>
      )}

      {commands && commands.length === 0 && (
        <span className="small muted">
          This challenge has no approved practice commands yet. The runner only executes commands the server
          publishes for this challenge.
        </span>
      )}

      {error && (
        <div className="banner banner-tone-warn" role="alert">
          <span className="banner-title">Command could not start</span>
          <div className="small">{error}</div>
        </div>
      )}

      {job && (
        <div className="stack" style={{ gap: 6 }}>
          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
            <Chip tone={jobStatusTone(job.status)}>{job.status}</Chip>
            {job.degraded && <Chip tone="warn">degraded runner</Chip>}
            {job.truncated && <Chip tone="warn" title="Older output was dropped under the output cap.">output truncated</Chip>}
            {job.exit_code !== null && <span className="small muted">{`exit code ${job.exit_code}`}</span>}
            <span className="small muted" style={{ marginLeft: 'auto' }}>
              {`job ${job.job_id.slice(0, 8)}`}
            </span>
          </div>
          {job.output_format === 'markdown' ? (
            <PlainMarkdown text={job.output} />
          ) : (
            <pre className="ws-command-output" aria-live="polite" aria-label="Command output">
              {job.output.length > 0 ? job.output : '(no output yet)'}
            </pre>
          )}
        </div>
      )}
    </div>
  )
}
