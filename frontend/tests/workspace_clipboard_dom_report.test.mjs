// Unit tests for the DOM clipboard policy telemetry (F1 review fix): a
// blocked paste carries its payload on clipboardData, but a blocked DROP
// carries it on dataTransfer — reportBlockedEvent must read both, otherwise
// paste-by-drop always reports without metadata.length and the server grades
// it low. Loaded through the Vite SSR pipeline like the other suites; fetch
// is stubbed so the reported body can be asserted without a backend.

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createServer } from 'vite'

async function withDomPolicyModule(run) {
  const server = await createServer({
    configFile: './vite.config.ts',
    server: { middlewareMode: true, ws: false },
    appType: 'custom',
    logLevel: 'error',
  })
  try {
    // One server (module registry) per run: the malpractice reporter is a
    // module singleton and coalesces same-type events within 5s, so every
    // case needs a fresh instance.
    const mod = await server.ssrLoadModule('/src/lib/workspace-sync/useClipboardPolicyDom.ts')
    return await run(mod)
  } finally {
    await server.close()
  }
}

/** Records POST bodies hitting the malpractice endpoint; everything else 404s. */
function stubMalpracticeFetch() {
  const posts = []
  const realFetch = globalThis.fetch
  globalThis.fetch = async (url, init = {}) => {
    const path = String(url instanceof URL ? url : url?.url ?? url)
    if (path.includes('/v1/malpractice/events')) {
      posts.push({ path, body: init.body ? JSON.parse(String(init.body)) : null })
      return new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      })
    }
    return new Response(JSON.stringify({ error: { code: 'NOT_FOUND', message: 'stub' } }), {
      status: 404,
      headers: { 'content-type': 'application/json' },
    })
  }
  return { posts, restore: () => { globalThis.fetch = realFetch } }
}

const dropEventWith = (payload) => ({
  type: 'drop',
  dataTransfer: { getData: (type) => (type === 'text' ? payload : '') },
})

const pasteEventWith = (payload) => ({
  type: 'paste',
  clipboardData: { getData: () => payload },
})

test('F1: a blocked DROP reports clipboard_paste with the dataTransfer payload length', async () => {
  await withDomPolicyModule((mod) => {
    const stub = stubMalpracticeFetch()
    try {
      mod.reportBlockedEvent('drop', dropEventWith('dropped payload'))
      assert.equal(stub.posts.length, 1, 'exactly one telemetry POST')
      assert.equal(stub.posts[0].body.type, 'clipboard_paste')
      assert.deepEqual(stub.posts[0].body.metadata, { length: 15 })
    } finally {
      stub.restore()
    }
  })
})

test('F1: a blocked paste still reports via clipboardData (unchanged behaviour)', async () => {
  await withDomPolicyModule((mod) => {
    const stub = stubMalpracticeFetch()
    try {
      mod.reportBlockedEvent('paste', pasteEventWith('pasted text here'))
      assert.equal(stub.posts.length, 1)
      assert.equal(stub.posts[0].body.type, 'clipboard_paste')
      assert.deepEqual(stub.posts[0].body.metadata, { length: 16 })
    } finally {
      stub.restore()
    }
  })
})

test('F1: a drop with no readable payload still reports, without a length', async () => {
  await withDomPolicyModule((mod) => {
    const stub = stubMalpracticeFetch()
    try {
      mod.reportBlockedEvent('drop', { type: 'drop' })
      assert.equal(stub.posts.length, 1)
      assert.equal(stub.posts[0].body.type, 'clipboard_paste')
      assert.equal('metadata' in stub.posts[0].body, false, 'no metadata.length when nothing was readable')
    } finally {
      stub.restore()
    }
  })
})

test('a blocked copy reports clipboard_copy without payload metadata', async () => {
  await withDomPolicyModule((mod) => {
    const stub = stubMalpracticeFetch()
    try {
      mod.reportBlockedEvent('copy', { type: 'copy' })
      assert.equal(stub.posts.length, 1)
      assert.equal(stub.posts[0].body.type, 'clipboard_copy')
      assert.equal('metadata' in stub.posts[0].body, false)
    } finally {
      stub.restore()
    }
  })
})
