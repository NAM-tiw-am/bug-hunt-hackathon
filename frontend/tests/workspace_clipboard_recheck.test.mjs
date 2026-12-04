// Tests for the v3.6 10.1.1 re-check wiring: the DOM event set per policy
// (including the context-menu suppression on non-CodeMirror surfaces, the gap
// the register flagged), the lease/freeze re-check trigger key, and the
// "policy flips on a lease event without reload" behavior driven ONLY by
// server-owned state.

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createServer } from 'vite'

async function withPolicyModule(run) {
  const server = await createServer({
    configFile: './vite.config.ts',
    server: { middlewareMode: true, ws: false },
    appType: 'custom',
    logLevel: 'error',
  })
  try {
    const policy = await server.ssrLoadModule('/src/lib/workspace-sync/clipboard-policy.ts')
    return await run(policy)
  } finally {
    await server.close()
  }
}

test('policyDomEvents: blocked levels guard the clipboard/drop classes plus the context menu', async () => {
  await withPolicyModule((p) => {
    for (const level of [1, 2, 4]) {
      const events = p.policyDomEvents(p.resolveClipboardPolicy(level))
      for (const required of p.CLIPBOARD_DOM_EVENTS) {
        assert.ok(events.includes(required), `level ${level} must block ${required}`)
      }
      assert.ok(events.includes(p.CONTEXT_MENU_EVENT), `level ${level} must suppress the context menu on non-CodeMirror surfaces`)
      assert.equal(events.length, p.CLIPBOARD_DOM_EVENTS.length + 1)
    }
    // The restrictive pre-server policy blocks everything, menu included.
    const restrictive = p.policyDomEvents(p.restrictiveClipboardPolicy())
    assert.ok(restrictive.includes(p.CONTEXT_MENU_EVENT))
    // Level 3 attaches nothing: normal copy/cut/paste and text drop.
    assert.deepEqual(p.policyDomEvents(p.resolveClipboardPolicy(3)), [])
  })
})

test('policyRecheckTriggers: every lease transition (issue/renew/revoke) and freeze flip yields a new key', async () => {
  await withPolicyModule((p) => {
    const lease = { write_epoch: 1, auth_version: 2, expires_at: null }
    const base = p.policyRecheckTriggers(lease, false)
    assert.equal(p.policyRecheckTriggers(lease, false), base, 'same lease + state = same key')
    assert.notEqual(p.policyRecheckTriggers({ ...lease, auth_version: 3 }, false), base, 'renewal/revocation bumps auth_version')
    assert.notEqual(p.policyRecheckTriggers({ ...lease, write_epoch: 2 }, false), base, 'a fenced workspace bumps write_epoch')
    assert.notEqual(p.policyRecheckTriggers(lease, true), base, 'the freeze flip must re-check')
    assert.notEqual(p.policyRecheckTriggers(null, false), base, 'a dropped lease must re-check')
    assert.equal(p.policyRecheckTriggers(null, false), 'none/none/open')
  })
})

test('policy flips on a lease event without reload, derived only from the server level', async () => {
  await withPolicyModule((p) => {
    // A teammate's lease renewal carries the fresh server state: the level
    // moved from 3 to 4 mid-session. The re-check recomputes from that
    // server level; the client's held policy object cannot keep clipboard.
    const held = p.resolveClipboardPolicy(3)
    const leaseBefore = { write_epoch: 1, auth_version: 2, expires_at: null }
    const leaseAfter = { write_epoch: 1, auth_version: 3, expires_at: null }
    assert.notEqual(p.policyRecheckTriggers(leaseBefore, false), p.policyRecheckTriggers(leaseAfter, false))
    const recheck = p.recheckClipboardPolicy(held, 4)
    assert.equal(recheck.changed, true)
    assert.equal(recheck.policy.copy, false)
    assert.equal(recheck.policy.cut, false)
    assert.equal(recheck.policy.paste, false)
    assert.equal(recheck.policy.drop, false)
    assert.equal(recheck.policy.readOnly, false, 'level 4 stays editable')
    // Re-running with the recomputed policy is stable (no oscillation).
    const again = p.recheckClipboardPolicy(recheck.policy, 4)
    assert.equal(again.changed, false)
    assert.equal(again.policy.level, 4)
  })
})
