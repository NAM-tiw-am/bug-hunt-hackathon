// Form-gating pins for the decimal points inputs (PDF-MAJ-6). The combined
// predicate pointsInputValid(raw, {min, max, requireNonZero?}) exists in
// src/admin/helpers.ts and is unit-tested in admin_decimal_validation.test.mjs
// — but a helper test alone cannot catch a form that stops gating on it (the
// original audit gap: the helper was correct while a form bypassed it). These
// pins read the ACTUAL page sources and assert each ledger-touching form
// really gates on the combined predicate in its disabled wiring and its
// submit-path guard, with the bounds the backend model demands:
//   - Scoreboard manual adjustment (ManualAdjustmentIn): nonzero, +/-10000;
//   - Malpractice penalty (PenaltyIn): gt 0 (0.01 floor), le 99999999.99;
//   - Dashboard dispute resolve (DisputeResolveIn.adjust_points): finite
//     within +/-99999999.99 (zero allowed).
// Plain fs + assert: no DOM needed. If a form moves its gating, update the
// pin to the new wiring — never delete it.

import { test } from 'node:test'
import { readFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'
import assert from 'node:assert/strict'

const SCOREBOARD_SRC = fileURLToPath(new URL('../../src/pages/admin/Scoreboard.tsx', import.meta.url))
const MALPRACTICE_SRC = fileURLToPath(new URL('../../src/pages/admin/Malpractice.tsx', import.meta.url))
const DASHBOARD_SRC = fileURLToPath(new URL('../../src/pages/admin/Dashboard.tsx', import.meta.url))

test('the scoreboard manual adjustment gates its disabled control and submit path on pointsInputValid', async () => {
  const src = await readFile(SCOREBOARD_SRC, 'utf8')

  // The combined predicate is in the wiring at all (not a local re-derivation).
  assert.match(src, /import \{[^}]*pointsInputValid[^}]*\} from '\.\.\/\.\.\/admin\/helpers'/, 'the page imports the shared gate from admin/helpers')
  assert.match(src, /pointsInputValid\(form\.points, \{ min: -10000, max: 10000, requireNonZero: true \}\)/, 'the manual-adjustment bounds match ManualAdjustmentIn (nonzero, +/-10000)')

  // Disabled wiring: the ConfirmButton stays disabled on an invalid amount.
  assert.match(
    src,
    /disabled=\{busy \|\| !elevated \|\| !effectiveStageId \|\| !effectiveTeamId \|\| !pointsOk \|\| !reasonOk\}/,
    'the append control is disabled while the points gate fails',
  )

  // Submit-path guard: apply() re-checks before the POST (PDF-MIN-13: the
  // disabled button alone does not stop an Enter-key submit).
  assert.match(src, /if \(!pointsOk \|\| !reasonOk \|\| !effectiveStageId \|\| !effectiveTeamId\) return/, 'the submit path refuses to POST an invalid amount')

  // The title hint surfaces the same rule to the operator.
  assert.match(src, /Points must be nonzero, at most 10000 in magnitude, with two decimals/, 'the gate explains the two-decimal rule')
})

test('the malpractice penalty gates its disabled control on pointsInputValid', async () => {
  const src = await readFile(MALPRACTICE_SRC, 'utf8')

  assert.match(src, /import \{[^}]*pointsInputValid[^}]*\} from '\.\.\/\.\.\/admin\/helpers'/, 'the page imports the shared gate from admin/helpers')
  assert.match(src, /pointsInputValid\(penaltyAmount, \{ min: 0\.01, max: PENALTY_MAX \}\)/, 'the penalty bounds match PenaltyIn (gt 0 via the 0.01 floor, le 99999999.99)')

  // Disabled wiring inside the step-up-gated ConfirmButton.
  assert.match(
    src,
    /disabled=\{\s*busy !== null \|\|\s*\n\s*!elevated \|\|\s*\n\s*!amountOk \|\|/,
    'the penalty control is disabled while the amount gate fails',
  )

  // The backend demands a positive two-decimal amount; the hint says so.
  assert.match(src, /Positive value, two decimals/, 'the amount input states the two-decimal rule')
})

test('the dashboard dispute resolution gates its control and submit path on pointsInputValid', async () => {
  const src = await readFile(DASHBOARD_SRC, 'utf8')

  assert.match(src, /import \{[^}]*pointsInputValid[^}]*\} from '\.\.\/\.\.\/admin\/helpers'/, 'the page imports the shared gate from admin/helpers')
  assert.match(src, /const ADJUST_BOUNDS = \{ min: -99_999_999\.99, max: 99_999_999\.99 \}/, 'the dispute bounds match DisputeResolveIn (finite within the NUMERIC(10,2) domain)')

  // Inline invalid marker on the adjust input (role="alert").
  assert.match(
    src,
    /f\.adjust !== '' && !pointsInputValid\(f\.adjust, ADJUST_BOUNDS\) && \(\s*\n\s*<div className="field-error" role="alert">/,
    'an invalid adjust value renders the inline alert',
  )

  // Disabled wiring on the resolve ConfirmButton.
  assert.match(
    src,
    /disabled=\{busy === d\.id \|\| !f\.outcome \|\| f\.resolution\.trim\(\)\.length < 3 \|\| \(f\.adjust !== '' && !pointsInputValid\(f\.adjust, ADJUST_BOUNDS\)\) \|\| !elevated\}/,
    'the resolve control is disabled while the adjust gate fails',
  )

  // Submit-path guard in resolve() before the POST.
  assert.match(src, /if \(f\.adjust !== '' && !pointsInputValid\(f\.adjust, ADJUST_BOUNDS\)\) \{\s*\n\s*setError\(/, 'the submit path refuses to resolve with an invalid adjust value')
})
