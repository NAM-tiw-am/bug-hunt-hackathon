// Pure command-job transition logic for the bounded runner panel (10.0 /
// 10.1 / 10.5). The React panel binds this to the API; tests drive it
// directly. The five statuses are exactly the spec's set; polling continues
// only while a job is queued or running, and a poll result is applied only
// when it belongs to the tracked job.

export type CommandJobStatus = 'queued' | 'running' | 'completed' | 'cancelled' | 'failed'

/** Exactly the five spec statuses; nothing else is rendered as one of them. */
export const COMMAND_JOB_STATUSES: readonly CommandJobStatus[] = [
  'queued',
  'running',
  'completed',
  'cancelled',
  'failed',
] as const

export function isCommandJobStatus(value: string): value is CommandJobStatus {
  return (COMMAND_JOB_STATUSES as readonly string[]).includes(value)
}

const TERMINAL: CommandJobStatus[] = ['completed', 'cancelled', 'failed']

export function isTerminalJobStatus(status: CommandJobStatus): boolean {
  return TERMINAL.includes(status)
}

/** Poll while the job still sits in the queue or runs on the fallback slot. */
export function shouldPollJob(status: CommandJobStatus): boolean {
  return status === 'queued' || status === 'running'
}

export type JobTone = 'info' | 'signal' | 'ok' | 'warn' | 'danger'

/** One status never changes color: queued=info, running=signal, completed=ok, cancelled=warn, failed=danger. */
export function jobStatusTone(status: CommandJobStatus): JobTone {
  switch (status) {
    case 'queued':
      return 'info'
    case 'running':
      return 'signal'
    case 'completed':
      return 'ok'
    case 'cancelled':
      return 'warn'
    case 'failed':
      return 'danger'
  }
}

export interface CommandJobView {
  job_id: string
  status: CommandJobStatus
  queue_position: number | null
  degraded: boolean
  output: string
  output_format: 'text' | 'markdown'
  truncated: boolean
  exit_code: number | null
  error: string | null
}

/**
 * Apply a poll result to the tracked job view. A poll for a different job
 * (stale timer after re-dispatch) is ignored. Terminal results clear the
 * queue position; degraded reflects the CURRENT transport state so the chip
 * is honest at render time.
 */
export function applyJobPoll(current: CommandJobView | null, next: CommandJobView): CommandJobView | null {
  if (current !== null && next.job_id !== current.job_id) return current
  const merged: CommandJobView = {
    ...next,
    degraded: current?.degraded ?? next.degraded,
    queue_position: isTerminalJobStatus(next.status) ? null : next.queue_position,
    // Output only ever grows into the cap; a poll must not erase earlier
    // output a bounded poll response omitted.
    output: next.output.length >= (current?.output.length ?? 0) ? next.output : current?.output ?? next.output,
  }
  return merged
}

/** Dispatch receipt -> initial job view (queued or running, with position). */
export function initialJobView(input: { job_id: string; status: CommandJobStatus; queue_position: number | null; degraded: boolean }): CommandJobView {
  return {
    job_id: input.job_id,
    status: input.status,
    queue_position: input.queue_position,
    degraded: input.degraded,
    output: '',
    output_format: 'text',
    truncated: false,
    exit_code: null,
    error: null,
  }
}
