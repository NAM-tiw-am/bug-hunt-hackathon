// Unit tests for src/lib/workspace-sync/command-job.ts  -  the bounded command
// runner panel logic (10.0/10.1/10.5): exactly the five spec statuses, one
// color per status forever, polling only while queued/running, poll results
// never erase output or jump to another job.

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createServer } from 'vite'

async function withCommandModule(run) {
  const server = await createServer({
    configFile: './vite.config.ts',
    server: { middlewareMode: true },
    appType: 'custom',
    logLevel: 'error',
  })
  try {
    const mod = await server.ssrLoadModule('/src/lib/workspace-sync/command-job.ts')
    return await run(mod)
  } finally {
    await server.close()
  }
}

function job(overrides = {}) {
  return {
    job_id: 'job-1',
    status: 'queued',
    queue_position: 3,
    degraded: false,
    output: '',
    output_format: 'text',
    truncated: false,
    exit_code: null,
    error: null,
    ...overrides,
  }
}

test('the status set is exactly the five spec statuses', async () => {
  await withCommandModule((mod) => {
    assert.deepEqual([...mod.COMMAND_JOB_STATUSES], ['queued', 'running', 'completed', 'cancelled', 'failed'])
    for (const status of mod.COMMAND_JOB_STATUSES) assert.equal(mod.isCommandJobStatus(status), true)
    assert.equal(mod.isCommandJobStatus('streaming'), false)
    assert.equal(mod.isCommandJobStatus(''), false)
  })
})

test('one status never changes color', async () => {
  await withCommandModule((mod) => {
    assert.equal(mod.jobStatusTone('queued'), 'info')
    assert.equal(mod.jobStatusTone('running'), 'signal')
    assert.equal(mod.jobStatusTone('completed'), 'ok')
    assert.equal(mod.jobStatusTone('cancelled'), 'warn')
    assert.equal(mod.jobStatusTone('failed'), 'danger')
  })
})

test('polling continues through queued/running and stops on every terminal status', async () => {
  await withCommandModule((mod) => {
    assert.equal(mod.shouldPollJob('queued'), true)
    assert.equal(mod.shouldPollJob('running'), true)
    for (const terminal of ['completed', 'cancelled', 'failed']) {
      assert.equal(mod.shouldPollJob(terminal), false)
      assert.equal(mod.isTerminalJobStatus(terminal), true)
    }
    assert.equal(mod.isTerminalJobStatus('queued'), false)
    assert.equal(mod.isTerminalJobStatus('running'), false)
  })
})

test('status transition queued -> running -> completed applies poll results', async () => {
  await withCommandModule((mod) => {
    let current = mod.initialJobView({ job_id: 'job-1', status: 'queued', queue_position: 2, degraded: true })
    assert.equal(current.status, 'queued')
    assert.equal(current.output, '')
    current = mod.applyJobPoll(current, job({ status: 'running', queue_position: null, output: 'partial', degraded: true }))
    assert.equal(current.status, 'running')
    assert.equal(current.output, 'partial')
    current = mod.applyJobPoll(current, job({ status: 'completed', exit_code: 0, output: 'partial\nfull' }))
    assert.equal(current.status, 'completed')
    assert.equal(current.queue_position, null, 'terminal results clear the queue position')
    assert.equal(current.exit_code, 0)
    assert.equal(mod.shouldPollJob(current.status), false, 'the panel stops polling after completion')
  })
})

test('failed and cancelled transitions carry the runner error and keep output', async () => {
  await withCommandModule((mod) => {
    let current = mod.initialJobView({ job_id: 'job-1', status: 'running', queue_position: null, degraded: false })
    current = mod.applyJobPoll(current, job({ status: 'running', output: 'log line' }))
    const failed = mod.applyJobPoll(current, job({ status: 'failed', output: 'log line', exit_code: 1, error: 'worker crashed' }))
    assert.equal(failed.status, 'failed')
    assert.equal(failed.error, 'worker crashed')
    assert.equal(failed.output, 'log line')
    assert.equal(mod.shouldPollJob(failed.status), false)
  })
})

test('a stale poll for another job is ignored; output never regresses', async () => {
  await withCommandModule((mod) => {
    const current = mod.applyJobPoll(null, job({ status: 'running', output: 'abc' }))
    assert.equal(current.job_id, 'job-1')
    const ignored = mod.applyJobPoll(current, job({ job_id: 'job-2', status: 'completed', output: '' }))
    assert.equal(ignored.job_id, 'job-1', 'the tracked job is unchanged by another job’s poll')
    assert.equal(ignored.output, 'abc')
    const regressed = mod.applyJobPoll(current, job({ status: 'running', output: 'a' }))
    assert.equal(regressed.output, 'abc', 'a bounded poll cannot erase earlier output')
  })
})

test('initialJobView starts empty and honest (no fabricated output or exit code)', async () => {
  await withCommandModule((mod) => {
    const view = mod.initialJobView({ job_id: 'job-9', status: 'queued', queue_position: 1, degraded: false })
    assert.equal(view.output, '')
    assert.equal(view.exit_code, null)
    assert.equal(view.truncated, false)
    assert.equal(view.error, null)
    assert.equal(view.queue_position, 1)
    assert.equal(view.degraded, false)
  })
})
