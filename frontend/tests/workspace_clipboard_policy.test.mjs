// Unit tests for src/lib/workspace-sync/clipboard-policy.ts (v3.6 10.1.1),
// loaded through the Vite SSR pipeline like the other suites. Covers all
// four levels, the exact-two-choices boundary the dialog relies on, the
// stale-lease re-check (policy can never widen from client state), and the
// honest deterrent disclosure text.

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

test('level 3 allows every clipboard interaction and text drop', async () => {
  await withPolicyModule((p) => {
    const policy = p.resolveClipboardPolicy(3)
    assert.equal(policy.level, 3)
    assert.equal(policy.readOnly, false)
    assert.equal(policy.copy, true)
    assert.equal(policy.cut, true)
    assert.equal(policy.paste, true)
    assert.equal(policy.drop, true)
    assert.equal(policy.suppressContextMenu, false)
    for (const action of ['copy', 'cut', 'paste', 'drop']) {
      assert.equal(p.policyDecision(policy, action), 'allowed')
    }
  })
})

test('levels 1 and 2 are read-only and still suppress clipboard; selection stays', async () => {
  await withPolicyModule((p) => {
    for (const level of [1, 2]) {
      const policy = p.resolveClipboardPolicy(level)
      assert.equal(policy.readOnly, true, `level ${level} must be read-only`)
      assert.equal(policy.copy, false)
      assert.equal(policy.cut, false)
      assert.equal(policy.paste, false)
      assert.equal(policy.drop, false)
      assert.equal(policy.suppressContextMenu, true)
      assert.equal(p.policyDecision(policy, 'copy'), 'blocked-readonly-level')
      assert.equal(p.policyDecision(policy, 'paste'), 'blocked-readonly-level')
    }
  })
})

test('level 4 stays editable but suppresses copy/cut/paste/drop', async () => {
  await withPolicyModule((p) => {
    const policy = p.resolveClipboardPolicy(4)
    assert.equal(policy.level, 4)
    assert.equal(policy.readOnly, false, 'level 4 remains editable')
    assert.equal(policy.copy, false)
    assert.equal(policy.cut, false)
    assert.equal(policy.paste, false)
    assert.equal(policy.drop, false)
    assert.equal(policy.suppressContextMenu, true)
    assert.equal(p.policyDecision(policy, 'cut'), 'blocked-level-policy')
  })
})

test('the re-check always recomputes from server state; local state cannot widen it', async () => {
  await withPolicyModule((p) => {
    // A stale client claiming level 3 locally is corrected to the server's 4.
    const current = p.resolveClipboardPolicy(3)
    const recheck = p.recheckClipboardPolicy(current, 4)
    assert.equal(recheck.changed, true)
    assert.equal(recheck.policy.level, 4)
    assert.equal(recheck.policy.copy, false)
    assert.equal(recheck.policy.readOnly, false)
    // Same server level: no change, no widening.
    const same = p.recheckClipboardPolicy(recheck.policy, 4)
    assert.equal(same.changed, false)
    assert.equal(same.policy.level, 4)
  })
})

test('lease checks distinguish valid, expired and unknown leases', async () => {
  await withPolicyModule((p) => {
    const now = Date.parse('2026-12-06T10:00:00.000Z')
    const valid = { write_epoch: 7, auth_version: 2, expires_at: '2026-12-06T11:00:00.000Z' }
    const expired = { write_epoch: 7, auth_version: 2, expires_at: '2026-12-06T09:00:00.000Z' }
    assert.equal(p.leaseRecheckOutcome(valid, now), 'lease-valid')
    assert.equal(p.leaseRecheckOutcome(expired, now), 'lease-expired')
    assert.equal(p.leaseRecheckOutcome(null, now), 'lease-unknown')
    assert.equal(p.leaseRecheckOutcome({ write_epoch: 7 }, now), 'lease-unknown')
    assert.equal(p.isLeaseUsable(valid, now), true)
    assert.equal(p.isLeaseUsable(expired, now), false)
    assert.equal(p.isLeaseUsable({ write_epoch: 0, expires_at: valid.expires_at }, now), false)
  })
})

test('the policy names exactly the DOM events and shortcuts section 10.1.1 lists', async () => {
  await withPolicyModule((p) => {
    assert.deepEqual([...p.CLIPBOARD_DOM_EVENTS].sort(), ['copy', 'cut', 'dragenter', 'dragover', 'drop', 'paste'])
    assert.deepEqual([...p.CLIPBOARD_KEYMAP_BINDINGS], ['Mod-c', 'Mod-x', 'Mod-v'])
  })
})

test('the disclosure states the deterrent honestly (OS clipboard, screenshots, OCR, devtools)', async () => {
  await withPolicyModule((p) => {
    const text = p.CLIPBOARD_DISCLOSURE
    assert.match(text, /deterrence policy, not a security boundary/)
    assert.match(text, /OS clipboard/)
    assert.match(text, /screenshots/)
    assert.match(text, /OCR/)
    assert.match(text, /developer tools/)
    assert.match(text, /manual retyping/)
  })
})

test('blocked actions get participant-facing explanations per level kind', async () => {
  await withPolicyModule((p) => {
    const l1 = p.resolveClipboardPolicy(1)
    assert.match(p.blockedActionLabel('copy', l1), /read-only level 1/)
    assert.match(p.blockedActionLabel('copy', l1), /line selection stays available/)
    const l4 = p.resolveClipboardPolicy(4)
    const label = p.blockedActionLabel('paste', l4)
    assert.match(label, /disabled by the level 4 policy/)
    assert.match(label, /deterrence policy, not a security boundary/)
  })
})

test('MAJOR 5: the restrictive pre-server policy blocks everything and never widens', async () => {
  await withPolicyModule((p) => {
    const restrictive = p.restrictiveClipboardPolicy()
    for (const action of ['copy', 'cut', 'paste', 'drop']) {
      assert.equal(restrictive[action], false, `${action} is blocked before the server level arrives`)
    }
    assert.equal(restrictive.readOnly, true)
    assert.equal(restrictive.suppressContextMenu, true)
    assert.equal(p.policyDecision(restrictive, 'copy'), 'blocked-readonly-level')
    // The route level is never a policy input: resolveClipboardPolicy is only
    // called with the server-owned level once the workspace response lands.
    assert.equal(p.resolveClipboardPolicy(3).copy, true)
    assert.equal(p.resolveClipboardPolicy(4).copy, false)
  })
})
