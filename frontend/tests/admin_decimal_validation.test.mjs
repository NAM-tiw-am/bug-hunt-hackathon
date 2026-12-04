// Review round 3 (M3) regression: the manual-adjustment and penalty forms
// must not gate on float-equality "two decimals" checks. Math.round(x*100)
// === x*100 is false for 1.1 (1.1*100 === 110.00000000000001) and friends,
// which permanently disabled the Confirm button for valid values. The pages
// now gate on hasAtMostTwoDecimals (string shape) plus the numeric range.

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createServer } from 'vite'

async function withHelpers(run) {
  const server = await createServer({
    configFile: './vite.config.ts',
    server: { middlewareMode: true, ws: false },
    appType: 'custom',
    logLevel: 'error',
  })
  try {
    const helpers = await server.ssrLoadModule('/src/admin/helpers.ts')
    return await run(helpers)
  } finally {
    await server.close()
  }
}

test('hasAtMostTwoDecimals accepts every value the backend Decimal accepts', async () => {
  await withHelpers(({ hasAtMostTwoDecimals }) => {
    // the exact values the old float-equality check rejected (M3 report)
    for (const value of ['1.1', '2.55', '0.07', '8.2', '8.20', '0.61', '12.34']) {
      assert.equal(hasAtMostTwoDecimals(value), true, `${value} must be accepted`)
    }
    // plain integers, negatives and surrounding whitespace
    for (const value of ['5', '-12.5', '-0.05', ' 1.1 ']) {
      assert.equal(hasAtMostTwoDecimals(value), true, `${value} must be accepted`)
    }
    // three decimals, junk, scientific notation, trailing dot: rejected
    for (const value of ['5.123', 'abc', '1e3', '5.', '', '  ', '+3', '1.1.1']) {
      assert.equal(hasAtMostTwoDecimals(value), false, `${value} must be rejected`)
    }
  })
})

test('the old float-equality check would reject values the new gate accepts', async () => {
  await withHelpers(({ hasAtMostTwoDecimals }) => {
    for (const value of ['1.1', '2.55', '0.07', '8.2']) {
      const n = Number(value)
      const oldCheck = Math.round(n * 100) === n * 100
      assert.equal(oldCheck, false, `${value} should demonstrate the old bug`)
      assert.equal(hasAtMostTwoDecimals(value), true, `${value} must pass the new gate`)
    }
  })
})

// Review round 4 (MAJ-6 support): the combined points gate the three ledger
// forms share. Bounds are encoded at the call sites from the backend models;
// the helper only combines shape + range (+ optional nonzero).
test('pointsInputValid combines the shape gate with the call-site bounds', async () => {
  await withHelpers(({ pointsInputValid }) => {
    // ManualAdjustmentIn: nonzero, +/-10000, two decimals.
    const manual = (raw) => pointsInputValid(raw, { min: -10000, max: 10000, requireNonZero: true })
    for (const value of ['1.1', '-12.5', '10000', '-10000', '0.01', ' 8.2 ']) {
      assert.equal(manual(value), true, `${value} must be accepted for manual adjustments`)
    }
    for (const value of ['0', '0.00', '10000.01', '-10000.01', '1.999', '1e3', 'abc', '']) {
      assert.equal(manual(value), false, `${value} must be rejected for manual adjustments`)
    }
    // PenaltyIn: amount > 0, le 99999999.99; the 0.01 floor excludes zero.
    const penalty = (raw) => pointsInputValid(raw, { min: 0.01, max: 99999999.99 })
    for (const value of ['0.01', '5', '99999999.99']) {
      assert.equal(penalty(value), true, `${value} must be accepted for penalties`)
    }
    for (const value of ['0', '-1', '100000000', '0.001', '']) {
      assert.equal(penalty(value), false, `${value} must be rejected for penalties`)
    }
    // DisputeResolveIn.adjust_points: zero is allowed (server skips the
    // ledger entry); magnitude stays inside the NUMERIC(10,2) domain.
    const dispute = (raw) => pointsInputValid(raw, { min: -99999999.99, max: 99999999.99 })
    assert.equal(dispute('0'), true, 'a zero dispute adjustment is allowed')
    assert.equal(dispute('-0.05'), true, 'a negative dispute adjustment is allowed')
    assert.equal(dispute('100000000'), false, 'beyond the ledger domain is rejected')
    assert.equal(dispute('1.234'), false, 'three decimals are rejected')
  })
})
