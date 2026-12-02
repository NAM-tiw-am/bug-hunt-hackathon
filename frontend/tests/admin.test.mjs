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

test('admin ui primitives render to markup-free React elements', async () => {
  await withModule('/src/admin/ui.tsx', ({ StatusDot, StatTile, Pagination }) => {
    const dot = StatusDot({ tone: 'ok', label: 'up' })
    assert.equal(dot.type, 'span')
    const tile = StatTile({ label: 'Teams', value: 3 })
    assert.equal(tile.type, 'div')
    assert.ok(tile.props.className.includes('stat-tile'))
    const pager = Pagination({ page: 1, pageSize: 25, total: 60, onPage: () => {}, onPageSize: () => {} })
    assert.equal(pager.type, 'div')
    assert.ok(pager.props.className.includes('admin-pagination'))
    assert.deepEqual(pager.props.children[0].props.children, ['1-25', ' of ', 60])
  })
})

test('admin icons export plain svg elements', async () => {
  await withModule('/src/admin/icons.tsx', ({ GridIcon, UsersIcon }) => {
    const icon = GridIcon({ size: 16 })
    assert.equal(icon.type, 'svg')
    assert.equal(String(icon.props['aria-hidden']), 'true')
    assert.equal(String(UsersIcon({}).props['aria-hidden']), 'true')
  })
})
