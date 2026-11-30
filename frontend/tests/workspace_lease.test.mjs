// Unit tests for the v3.6 workspace lease chain (section 6.2):
//   - POST /v1/workspaces/lease {level_no} + POST .../lease/renew {lease_token}
//     through the real fetch seam (headers, bearer auth, error envelopes).
//   - The active lease store installs the token that the autosave PATCH sends
//     as X-Workspace-Lease and the notify socket reads.
//   - The lease lifecycle controller: issue on start, renew at ~60% TTL,
//     re-issue on an expiry-classified renewal failure, clear on stop.

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createServer } from 'vite'

// Expiry rides the test clock so the 60% renewal math stays deterministic.
const LEASE_PAYLOAD = () => ({
  lease_token: 'lease-token-abc-1234567890',
  lease_expires_at: new Date(Date.now() + 10 * 60 * 1000).toISOString(),
  write_epoch: 1,
  auth_version: 2,
  write_until: null,
  status: 'open',
  level_no: 3,
  revision: 7,
  state_hash: 'hash-7',
  snapshot_revision: 7,
  workspace_id: 'ws-11111111-2222-3333-4444-555555555555',
})

async function withLeaseModules(run) {
  const server = await createServer({
    configFile: './vite.config.ts',
    server: { middlewareMode: true },
    appType: 'custom',
    logLevel: 'error',
  })
  try {
    const apiMod = await server.ssrLoadModule('/src/lib/api.ts')
    const workspaceApi = await server.ssrLoadModule('/src/lib/workspace-api.ts')
    const leaseLifecycle = await server.ssrLoadModule('/src/lib/workspace-sync/useWorkspaceLease.ts')
    return await run({ apiMod, workspaceApi, leaseLifecycle })
  } finally {
    await server.close()
  }
}

function jsonResponse(payload, status = 200) {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

const flushTasks = async (times = 3) => {
  for (let i = 0; i < times; i++) await new Promise((resolve) => setImmediate(resolve))
}

test('lease issuance rides bearer auth and installs the X-Workspace-Lease header on the autosave PATCH', async () => {
  await withLeaseModules(async ({ apiMod, workspaceApi }) => {
    const calls = []
    const payload = LEASE_PAYLOAD()
    const originalFetch = globalThis.fetch
    globalThis.fetch = async (path, init) => {
      calls.push({ path, headers: init?.headers ?? {}, body: init?.body })
      if (String(path).endsWith('/v1/workspaces/lease')) return jsonResponse(payload)
      if (String(path).includes('/v1/workspaces/ws-11111111-2222-3333-4444-555555555555/changes')) {
        return jsonResponse({
          client_change_id: JSON.parse(init.body).client_change_id,
          workspace_id: payload.workspace_id,
          revision: 8,
          change_hash: 'h',
          committed_at: '2026-11-30T12:00:01.000Z',
        })
      }
      throw new Error(`unexpected fetch ${path}`)
    }
    try {
      apiMod.setAccessToken('access-token-1')
      const lease = await workspaceApi.issueWorkspaceLease(3)
      const issueCall = calls.at(-1)
      assert.equal(issueCall.path, '/v1/workspaces/lease')
      assert.equal(JSON.parse(issueCall.body).level_no, 3, 'POST /v1/workspaces/lease body is {level_no}')
      assert.equal(issueCall.headers.Authorization, 'Bearer access-token-1', 'bearer auth rides the lease issue')
      assert.equal(issueCall.headers['X-BHCTF-Client'], 'web')
      assert.equal(issueCall.headers['X-Client-Version'], apiMod.CLIENT_VERSION, 'client version header present')
      assert.deepEqual(lease, payload, 'the lease payload parses into the WorkspaceLease shape')

      // The issued lease is installed in the store (the participant page does
      // exactly this through the lease lifecycle controller); the autosave
      // PATCH then picks the token up from the store alone.
      workspaceApi.storeActiveWorkspaceLease(lease)
      assert.equal(workspaceApi.getActiveWorkspaceLease(), lease.lease_token)
      assert.deepEqual(workspaceApi.getActiveWorkspaceLeaseRecord(), lease)

      const receipt = await workspaceApi.patchWorkspaceChanges(lease.workspace_id, {
        client_change_id: 'change-1',
        base_revision: 7,
        change_bytes: '{"files":{}}',
        change_hash: 'abc',
        recovery: false,
      })
      assert.equal(receipt.revision, 8)
      const patchCall = calls.at(-1)
      assert.equal(patchCall.headers['X-Workspace-Lease'], lease.lease_token, 'the fetch seam receives the lease header')
    } finally {
      globalThis.fetch = originalFetch
      apiMod.setAccessToken(null)
      workspaceApi.setActiveWorkspaceLease(null)
    }
  })
})

test('renew posts the lease token to /lease/renew; clearing the store makes the PATCH fail honestly', async () => {
  await withLeaseModules(async ({ apiMod, workspaceApi }) => {
    const calls = []
    const payload = LEASE_PAYLOAD()
    const originalFetch = globalThis.fetch
    globalThis.fetch = async (path, init) => {
      calls.push({ path, headers: init?.headers ?? {}, body: init?.body })
      if (String(path).includes('/changes') && !(init?.headers ?? {})['X-Workspace-Lease']) {
        // The shipped contract: writes without a lease are rejected.
        return jsonResponse({ error: { code: 'WORKSPACE_LEASE_EXPIRED', message: 'no lease header', request_id: '', details: {} } }, 401)
      }
      return jsonResponse(payload)
    }
    try {
      workspaceApi.setActiveWorkspaceLease(null)
      const renewed = await workspaceApi.renewWorkspaceLease(payload.workspace_id, 'lease-token-abc-1234567890')
      const call = calls.at(-1)
      assert.equal(call.path, `/v1/workspaces/${payload.workspace_id}/lease/renew`)
      assert.equal(JSON.parse(call.body).lease_token, 'lease-token-abc-1234567890', 'POST {lease_token}')
      assert.deepEqual(renewed, payload)
      assert.equal(workspaceApi.getActiveWorkspaceLease(), null, 'renew is transport-only; the lifecycle installs tokens')
      workspaceApi.storeActiveWorkspaceLease(renewed)
      assert.equal(workspaceApi.getActiveWorkspaceLease(), renewed.lease_token, 'storing the renewed record installs the token')

      workspaceApi.setActiveWorkspaceLease(null)
      assert.equal(workspaceApi.getActiveWorkspaceLease(), null)
      assert.equal(workspaceApi.getActiveWorkspaceLeaseRecord(), null, 'the full record is cleared with the token')
      await assert.rejects(
        () => workspaceApi.patchWorkspaceChanges(payload.workspace_id, {
          client_change_id: 'change-2',
          base_revision: 8,
          change_bytes: '{"files":{}}',
          change_hash: 'abc',
        }),
        /lease/i,
        'an empty lease store fails honestly (server rejects the write)',
      )
    } finally {
      globalThis.fetch = originalFetch
      apiMod.setAccessToken(null)
      workspaceApi.setActiveWorkspaceLease(null)
    }
  })
})

test('lease lifecycle: issue on start, renew at ~60% TTL, re-issue on an expired renewal, clear on stop', async () => {
  await withLeaseModules(async ({ apiMod, leaseLifecycle, workspaceApi }) => {
    let issued = 0
    let renewed = 0
    let renewToken = null
    const payload = LEASE_PAYLOAD()
    const issueLease = async (levelNo) => {
      issued += 1
      assert.equal(levelNo, 3)
      return { ...payload, lease_token: `lease-token-issue-${issued}` }
    }
    const renewLease = async (workspaceId, leaseToken) => {
      renewed += 1
      renewToken = leaseToken
      if (renewed === 1) {
        throw new apiMod.ApiRequestError({
          code: 'WORKSPACE_LEASE_EXPIRED',
          serverMessage: 'Your workspace lease is stale. Reauthorize to continue.',
          status: 409,
        })
      }
      return { ...payload, lease_token: `lease-token-renew-${renewed}` }
    }
    // Manual timers: tests drive the renewal tick explicitly.
    const pendingTimers = []
    const timers = {
      setTimeout(fn, ms) {
        pendingTimers.push({ fn, ms })
        return pendingTimers.length
      },
      clearTimeout() {},
    }
    const controller = leaseLifecycle.createWorkspaceLeaseController({ levelNo: 3, timers, issueLease, renewLease })
    await flushTasks()
    assert.equal(controller.getView().state, 'active')
    assert.equal(issued, 1, 'the lease is issued on controller start')
    assert.equal(workspaceApi.getActiveWorkspaceLease(), 'lease-token-issue-1', 'the token store is installed')
    assert.equal(pendingTimers.length, 1, 'one renewal timer is armed')
    assert.ok(Math.abs(pendingTimers[0].ms - Math.round(10 * 60 * 1000 * leaseLifecycle.LEASE_RENEW_FRACTION)) < 10,
      'renewal rides ~60% of the observed TTL')

    // Renewal tick 1: the server refuses the stale lease -> fresh issue.
    pendingTimers[0].fn()
    await flushTasks()
    assert.equal(issued, 2, 'an expired renewal re-ISSUES instead of retrying renewal')
    assert.equal(controller.getView().state, 'active')
    assert.equal(workspaceApi.getActiveWorkspaceLease(), 'lease-token-issue-2')

    // Renewal tick 2: server accepts the renewal -> refreshed token stored.
    pendingTimers.at(-1).fn()
    await flushTasks()
    assert.equal(renewed, 2)
    assert.equal(renewToken, 'lease-token-issue-2', 'renewal posts the CURRENT lease token')
    assert.equal(workspaceApi.getActiveWorkspaceLease(), 'lease-token-renew-2')

    // Stop clears the active lease (unmount path).
    controller.stop()
    assert.equal(workspaceApi.getActiveWorkspaceLease(), null, 'stop drops the active lease')
  })
})

test('lease lifecycle: a failed issue parks in the error state and retries on the bounded cadence', async () => {
  await withLeaseModules(async ({ apiMod, leaseLifecycle, workspaceApi }) => {
    let issued = 0
    const payload = LEASE_PAYLOAD()
    const issueLease = async () => {
      issued += 1
      if (issued === 1) throw new Error('network down')
      return { ...payload, lease_token: `lease-token-issue-${issued}` }
    }
    const pendingTimers = []
    const timers = {
      setTimeout(fn, ms) {
        pendingTimers.push({ fn, ms })
        return pendingTimers.length
      },
      clearTimeout() {},
    }
    const controller = leaseLifecycle.createWorkspaceLeaseController({ levelNo: 3, timers, issueLease })
    await flushTasks()
    assert.equal(issued, 1)
    assert.equal(controller.getView().state, 'error')
    assert.equal(workspaceApi.getActiveWorkspaceLease(), null, 'no stale token stays installed')
    assert.equal(pendingTimers.at(-1).ms, leaseLifecycle.LEASE_REISSUE_RETRY_MS, 'bounded re-issue cadence')

    pendingTimers.at(-1).fn()
    await flushTasks()
    assert.equal(issued, 2)
    assert.equal(controller.getView().state, 'active')
    assert.equal(workspaceApi.getActiveWorkspaceLease(), 'lease-token-issue-2')
    controller.stop()
  })
})

test('pure lease helpers: renewal delay is ~60% of TTL; recovery re-issues on expiry-classified failures', async () => {
  await withLeaseModules(async ({ apiMod, leaseLifecycle }) => {
    const nowMs = Date.parse('2026-11-30T11:00:00.000Z')
    const expires = '2026-11-30T11:10:00.000Z'
    assert.equal(leaseLifecycle.leaseRenewalDelayMs(expires, nowMs, nowMs), 6 * 60 * 1000, '60 percent of a 10 min TTL')
    assert.equal(leaseLifecycle.leaseRenewalDelayMs('2026-11-30T11:00:01.000Z', nowMs, nowMs), leaseLifecycle.LEASE_RENEW_MIN_MS,
      'tiny TTL is floored so the endpoint cannot spin')
    assert.equal(leaseLifecycle.leaseRenewalDelayMs('2026-11-30T10:00:00.000Z', nowMs, nowMs), 0, 'already expired: re-issue now')
    assert.equal(leaseLifecycle.leaseRenewalDelayMs('not-a-date', nowMs, nowMs), leaseLifecycle.LEASE_RENEW_MIN_MS)

    const expired = new apiMod.ApiRequestError({ code: 'WORKSPACE_LEASE_EXPIRED', serverMessage: 'stale', status: 409 })
    const forbidden = new apiMod.ApiRequestError({ code: 'AUTH_FORBIDDEN', serverMessage: 'no', status: 403 })
    const network = new apiMod.ApiRequestError({ code: 'NETWORK', serverMessage: 'down', network: true, status: 0 })
    assert.equal(leaseLifecycle.leaseRecoveryAction(expired), 'reissue')
    assert.equal(leaseLifecycle.leaseRecoveryAction(forbidden), 'reissue')
    assert.equal(leaseLifecycle.leaseRecoveryAction(network), 'retry-later')
    assert.equal(leaseLifecycle.leaseRecoveryAction(null), 'retry-later')
    assert.equal(leaseLifecycle.leaseRecoveryAction(new Error('plain')), 'retry-later')
  })
})
