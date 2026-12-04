import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createServer } from 'vite'

async function withModule(path, run) {
  const server = await createServer({ configFile: './vite.config.ts', server: { middlewareMode: true }, appType: 'custom' })
  try {
    const mod = await server.ssrLoadModule(path)
    await run(mod)
  } finally {
    await server.close()
  }
}

test('parseCsv tests removed with the orphaned src/admin/csv.ts module', async () => {
  // PDF-MIN-17: csv.ts had no importers left, so the module and its three
  // tests (parseCsv / validateParticipantRow / normalizeParticipantRow) were
  // deleted together; this file keeps the scoring.ts coverage, which is live
  // (imported by src/admin/store.tsx).
  const { existsSync } = await import('node:fs')
  const { fileURLToPath } = await import('node:url')
  const csvPath = fileURLToPath(new URL('../src/admin/csv.ts', import.meta.url))
  assert.equal(existsSync(csvPath), false, 'the orphaned csv module must stay deleted')
})

function team(over = {}) {
  return { id: 't1', name: 'T', status: 'active', capacity: 5, createdAt: '', joinCode: '', functionalScore: 40, evaluationScore: 10, ctfBonus: 5, penalties: 3, ...over }
}

test('teamTotal = functional + evaluation + ctf - penalties + positive adjustments - applied penalties', async () => {
  await withModule('/src/admin/scoring.ts', ({ teamTotal, penaltiesFor }) => {
    const t = team()
    assert.equal(teamTotal(t, []), 40 + 10 + 5 - 3)
    const adjustments = [
      { id: '1', teamId: 't1', teamName: 'T', amount: 5, reason: '', category: 'administrative', adminIdentity: '', timestamp: '', previousScore: 0, updatedScore: 0, incidentId: null },
      { id: '2', teamId: 't1', teamName: 'T', amount: -4, reason: '', category: 'penalty', adminIdentity: '', timestamp: '', previousScore: 0, updatedScore: 0, incidentId: null },
    ]
    assert.equal(penaltiesFor(t, adjustments), 3 + 4)
    assert.equal(teamTotal(t, adjustments), 40 + 10 + 5 - 3 - 4 + 5)
    const otherTeam = [{ id: '3', teamId: 'zz', teamName: '', amount: 100, reason: '', category: 'administrative', adminIdentity: '', timestamp: '', previousScore: 0, updatedScore: 0, incidentId: null }]
    assert.equal(teamTotal(t, otherTeam), 40 + 10 + 5 - 3)
  })
})
