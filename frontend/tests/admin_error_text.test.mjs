// F-07 (control-panel audit): FastAPI request-validation 422 payloads reach
// staff error banners through adminErrorText (frontend/src/components/StepUp.tsx).
// The audited banner rendered "[object Object]" for the real 422 envelope
// (POST /v1/admin/events/{id}/time-adjustment without `reason`), hiding which
// field failed and why. These pins hold the helper to field-level rendering,
// using the exact live envelope shape the audit captured, plus the scalar and
// absent-details shapes every existing page relies on.

import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createServer } from 'vite'

let viteServer

test.before(async () => {
  viteServer = await createServer({
    configFile: './vite.config.ts',
    server: { middlewareMode: true, appType: 'custom', hmr: false, ws: false },
    logLevel: 'error',
    optimizeDeps: { noDiscovery: true },
  })
})

test.after(async () => {
  if (viteServer) await viteServer.close()
})

const loadStepUp = () => viteServer.ssrLoadModule('/src/components/StepUp.tsx')
const loadApi = () => viteServer.ssrLoadModule('/src/lib/api.ts')

test('a real FastAPI 422 envelope renders the failing field, never [object Object]', async () => {
  const { ApiRequestError } = await loadApi()
  const { adminErrorText } = await loadStepUp()
  const err = new ApiRequestError({
    code: 'VALIDATION_ERROR',
    serverMessage: 'Request validation failed.',
    status: 422,
    details: {
      errors: [
        { type: 'missing', loc: ['body', 'reason'], msg: 'Field required' },
        { type: 'string_too_short', loc: ['body', 'reason'], msg: 'String should have at least 3 characters' },
      ],
    },
  })
  assert.equal(
    adminErrorText(err),
    'Request validation failed. (body.reason: Field required; body.reason: String should have at least 3 characters)',
  )
  assert.ok(!adminErrorText(err).includes('[object Object]'), 'the object dump must never surface')
})

test('a single-entry 422 envelope renders loc and msg', async () => {
  const { ApiRequestError } = await loadApi()
  const { adminErrorText } = await loadStepUp()
  const err = new ApiRequestError({
    code: 'VALIDATION_ERROR',
    serverMessage: 'Request validation failed.',
    status: 422,
    details: { errors: [{ type: 'greater_than_equal', loc: ['body', 'delta_seconds'], msg: 'Input should be greater than or equal to -3600' }] },
  })
  assert.equal(
    adminErrorText(err),
    'Request validation failed. (body.delta_seconds: Input should be greater than or equal to -3600)',
  )
})

test('scalar details and absent details keep their previous rendering', async () => {
  const { ApiRequestError } = await loadApi()
  const { adminErrorText } = await loadStepUp()
  assert.equal(
    adminErrorText(new ApiRequestError({
      code: 'VALIDATION_ERROR',
      serverMessage: 'Some fields are invalid.',
      status: 422,
      details: { kind: 'Only main stages can be created here; use level bootstrap.' },
    })),
    'Some fields are invalid. (Only main stages can be created here; use level bootstrap.)',
  )
  assert.equal(
    adminErrorText(new ApiRequestError({ code: 'NOT_FOUND', serverMessage: 'No active event for announcements.' })),
    'No active event for announcements.',
  )
  assert.equal(adminErrorText(new Error('boom')), 'Operation failed.')
})
