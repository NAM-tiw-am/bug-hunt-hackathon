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
    server: { middlewareMode: true },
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
