// Bounded pre-defined command runner panel (v3.6 sections 10.0, 10.1, 10.5).
//
// The command selector is populated ONLY from the server's per-challenge
// allowlist; the API validates allowlist membership again server-side. Jobs
// surface the five required statuses (queued / running / completed /
// cancelled / failed) plus queue position and degraded flags. Output renders
// as PLAIN TEXT nodes, or through the repository's safe markdown renderer
// when the server says the output is markdown — never as HTML. There is no
// terminal emulator here: output arrives through this capped panel.

import { useCallback, useEffect, useState } from 'react'
import type { JSX } from 'react'
import {
  dispatchWorkspaceCommand,
  fetchCommandJob,
  fetchWorkspaceCommands,
} from '../../../lib/workspace-api'
import type { CommandJob, WorkspaceCommandSpec } from '../../../lib/workspace-api'
import {
  COMMAND_JOB_STATUSES,
  applyJobPoll,
  initialJobView,
  isCommandJobStatus,
  jobStatusTone,
  shouldPollJob,
} from '../../../lib/workspace-sync/command-job'
import type { CommandJobView } from '../../../lib/workspace-sync/command-job'
import { PlainMarkdown } from '../../../ui/components'
import { Button, Chip, EmptyState } from '../../../ui/components'

/** Wire jobs are narrowed through the spec's five-status set; anything else
    from the wire is surfaced as raw text, never as a spec status. */
export { COMMAND_JOB_STATUSES }

const POLL_ACTIVE_MS = 2000

function toJobView(job: CommandJob): CommandJobView | null {
  if (!isCommandJobStatus(job.status)) return null
  return {
    job_id: job.job_id,
    status: job.status,
    queue_position: job.queue_position,
    degraded: job.degraded,
    output: job.output,
    output_format: job.output_format,
    truncated: job.truncated,
    exit_code: job.exit_code,
    error: job.error,
  }
}

export function CommandPanel(props: {
  workspaceId: string | null
  /** Server-published allowlist; null = not loaded yet, [] = none published. */
  allowedCommands: WorkspaceCommandSpec[] | null
  /** Commands disabled entirely (read-only levels: disabled in UI and API). */
  disabled: boolean
  /** True while the runner path is degraded (banner + honest chips). */
  degraded: boolean
}): JSX.Element {
  const { workspaceId, allowedCommands, disabled, degraded } = props

  const [commands, setCommands] = useState<WorkspaceCommandSpec[] | null>(allowedCommands)
  const [selectedId, setSelectedId] = useState<string>('')
  const [job, setJob] = useState<CommandJobView | null>(null)
  const [dispatching, setDispatching] = useState(false)
  const [error, setError] = useState<string | null>(null)

  // When the server allowlist arrives via props (workspace snapshot), adopt
  // it; otherwise fetch it once from the commands endpoint.
  useEffect(() => {
    if (allowedCommands !== null) {
      setCommands(allowedCommands)
      return
    }
    if (!workspaceId) return
    let cancelled = false
    void fetchWorkspaceCommands(workspaceId)
      .then((res) => {
        if (!cancelled) {
          setCommands(res.commands)
          if (res.commands.length > 0) setSelectedId((current) => current || res.commands[0].id)
        }
      })
      .catch(() => {
        if (!cancelled) setCommands([])
      })
    return () => {
      cancelled = true
    }
  }, [allowedCommands, workspaceId])

  useEffect(() => {
    if (commands && commands.length > 0 && !selectedId) setSelectedId(commands[0].id)
  }, [commands, selectedId])

  // Poll while a job is queued/running; the pure transition helpers decide
  // when a terminal status stops the poller.
  const jobStatus = job?.status
  const jobId = job?.job_id
  useEffect(() => {
    if (!workspaceId || !jobId || jobStatus === undefined || !shouldPollJob(jobStatus)) return
    const target = jobId
    const tick = (): void => {
      void fetchCommandJob(workspaceId, target)
        .then((next) => {
          const view = toJobView(next)
          if (view) setJob((current) => applyJobPoll(current, view))
        })
        .catch((err: unknown) => {
          setError(err instanceof Error ? err.message : 'Could not refresh job status')
        })
    }
    const timer = window.setInterval(tick, POLL_ACTIVE_MS)
    return () => window.clearInterval(timer)
  }, [workspaceId, jobId, jobStatus])

  const runCommand = useCallback((): void => {
    if (!workspaceId || !selectedId || disabled || dispatching) return
    setDispatching(true)
    setError(null)
    void dispatchWorkspaceCommand(workspaceId, selectedId)
      .then((dispatched) => {
        setJob(initialJobView({ ...dispatched, degraded }))
      })
      .catch((err: unknown) => {
        setError(err instanceof Error ? err.message : 'The runner rejected this command.')
      })
      .finally(() => setDispatching(false))
  }, [workspaceId, selectedId, disabled, dispatching, degraded])

  if (disabled) {
    return (
      <EmptyState
        title="Commands are disabled at this level"
        note="This level has no approved practice commands. Practice runs open with the editable levels."
      />
    )
  }

  return (
    <div className="stack" style={{ gap: 8 }} aria-label="Bounded command runner">
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
        <label className="small" htmlFor="ws-command-select">
          Approved command
        </label>
        <select
          id="ws-command-select"
          value={selectedId}
          onChange={(e) => setSelectedId(e.target.value)}
          disabled={!commands || commands.length === 0}
          style={{ maxWidth: '100%' }}
        >
          {!commands && <option value="">Loading allowlist…</option>}
          {commands && commands.length === 0 && <option value="">No approved commands published</option>}
          {commands?.map((command) => (
            <option key={command.id} value={command.id}>
              {command.label}
            </option>
          ))}
        </select>
        <Button size="sm" variant="primary" onClick={runCommand} disabled={!workspaceId || !selectedId || dispatching || !commands || commands.length === 0}>
          {dispatching ? 'Dispatching…' : 'Run'}
        </Button>
        {degraded && (
          <Chip tone="warn" title="The isolated runner is answering slowly; jobs may queue longer than usual.">
            runner degraded
          </Chip>
        )}
      </div>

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
            {job.status === 'queued' && job.queue_position !== null && (
              <Chip tone="info">{`queue position ${job.queue_position}`}</Chip>
            )}
            {job.degraded && <Chip tone="warn">degraded runner</Chip>}
            {job.truncated && <Chip tone="warn" title="Older output was dropped under the output cap.">output truncated</Chip>}
            {job.exit_code !== null && <span className="small muted">{`exit code ${job.exit_code}`}</span>}
            <span className="small muted" style={{ marginLeft: 'auto' }}>
              {`job ${job.job_id.slice(0, 8)}`}
            </span>
          </div>
          {job.error && <div className="small">{`Runner error: ${job.error}`}</div>}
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
