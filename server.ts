import http from 'node:http'
import { createRequire } from 'node:module'
import path from 'node:path'
import { pathToFileURL } from 'node:url'
import express from 'express'
import cookieParser from 'cookie-parser'
import rateLimit from 'express-rate-limit'
import { WebSocketServer } from 'ws'
import type { WebSocket } from 'ws'
import { HttpApiError, requestContextMiddleware, sendApiError } from './server/auth.js'
import { createPublicAuthRouter } from './server/routes-public-auth.js'
import { createParticipantRouter, registerWorkspaceNotifier } from './server/routes-participant.js'
import { createStaffRouter } from './server/routes-staff.js'
import { store } from './server/store.js'

const PORT = Number(process.env.PORT || 3000)
const IS_PROD = process.env.NODE_ENV === 'production'

// Double-submit CSRF check: when the client holds a csrf-token cookie it must echo
// the same value in the x-csrf-token header. Requests without the cookie pass
// through so first visits bootstrap cleanly.
function csrfProtect(req: express.Request, res: express.Response, next: express.NextFunction): void {
  const cookieToken = req.cookies?.['csrf-token']
  if (typeof cookieToken === 'string' && cookieToken.length > 0) {
    const headerToken = String(req.headers['x-csrf-token'] ?? '')
    if (cookieToken !== headerToken) {
      sendApiError(req, res, 'AUTH_FORBIDDEN', {}, 'CSRF token mismatch.')
      return
    }
  }
  next()
}

async function startServer() {
  const app = express()
  app.set('trust proxy', 1)

  app.use(requestContextMiddleware)
  app.use(express.json({ limit: '5mb' }))
  app.use(cookieParser())
  app.use(csrfProtect)

  // Generous global rate limit; this mock server only serves local demo traffic
  // and must never throttle normal demo or test flows.
  const apiLimiter = rateLimit({ windowMs: 15 * 60 * 1000, limit: 3000, standardHeaders: 'draft-8', legacyHeaders: false })
  app.use(apiLimiter)

  // Health endpoints matching backend/app/main.py
  app.get('/health', (_req, res) => {
    res.json({ status: 'ok', app: 'ok', gt: 'ok' })
  })

  app.get('/readyz', (_req, res) => {
    res.json({ status: 'ok', app: 'ok', gt: 'ok' })
  })

  // API v1 routers
  const apiRouter = express.Router()
  apiRouter.use(createPublicAuthRouter())
  apiRouter.use(createParticipantRouter())
  apiRouter.use(createStaffRouter())
  app.use('/v1', apiRouter)

  // JSON 404 fallback for unknown /v1 routes (Express 5 safe prefix middleware)
  app.use('/v1', (req, res) => {
    sendApiError(req, res, 'NOT_FOUND', {}, `Endpoint ${req.method} /v1${req.path} not found.`)
  })

  // Frontend serving: Vite middleware in development, static dist in production
  if (!IS_PROD) {
    const reqResolve = createRequire(import.meta.url)
    const frontendRoot = path.resolve(process.cwd(), 'frontend')
    const viteEntry = reqResolve.resolve('vite', { paths: [process.cwd(), frontendRoot] })
    const { createServer: createViteServer } = (await import(pathToFileURL(viteEntry).href)) as {
      createServer: (opts: Record<string, unknown>) => Promise<{ middlewares: express.RequestHandler }>
    }
    const vite = await createViteServer({
      root: frontendRoot,
      configFile: path.join(frontendRoot, 'vite.config.ts'),
      server: {
        middlewareMode: true,
        hmr: false,
      },
      appType: 'spa',
    })
    app.use(vite.middlewares)
  } else {
    const distDir = path.resolve(process.cwd(), 'frontend', 'dist')
    app.use(express.static(distDir))
    app.use((req, res, next) => {
      if (req.method !== 'GET' || req.path.startsWith('/v1')) {
        next()
        return
      }
      res.sendFile(path.join(distDir, 'index.html'))
    })
  }

  // Centralized error envelope handler
  app.use((err: unknown, req: express.Request, res: express.Response, _next: express.NextFunction) => {
    if (res.headersSent) return
    if (err instanceof HttpApiError) {
      sendApiError(req, res, err.code, err.details, err.message)
      return
    }
    const syntaxErr = err as { type?: string; status?: number }
    if (syntaxErr?.type === 'entity.parse.failed' || syntaxErr?.status === 400) {
      sendApiError(req, res, 'VALIDATION_ERROR', {}, 'Malformed JSON request body.')
      return
    }
    if (syntaxErr?.type === 'entity.too.large' || syntaxErr?.status === 413) {
      sendApiError(req, res, 'BODY_TOO_LARGE')
      return
    }
    console.error('[server] unhandled error:', err)
    sendApiError(req, res, 'INTERNAL_ERROR')
  })

  const server = http.createServer(app)

  // WebSocket server for workspace revision notifications: /v1/workspaces/:id/notify?token=...
  const wss = new WebSocketServer({ noServer: true })
  const workspaceSubscribers = new Map<string, Set<WebSocket>>()

  registerWorkspaceNotifier((workspaceId, frame) => {
    const subs = workspaceSubscribers.get(workspaceId)
    if (!subs || subs.size === 0) return
    const payload = JSON.stringify(frame)
    for (const sock of subs) {
      if (sock.readyState === sock.OPEN) {
        sock.send(payload)
      }
    }
  })

  wss.on('connection', (socket: WebSocket, req: http.IncomingMessage, workspaceId: string) => {
    void req
    let subs = workspaceSubscribers.get(workspaceId)
    if (!subs) {
      subs = new Set<WebSocket>()
      workspaceSubscribers.set(workspaceId, subs)
    }
    subs.add(socket)

    const ws = store.workspaces.get(workspaceId)
    if (ws) {
      socket.send(
        JSON.stringify({
          workspace_id: ws.workspaceId,
          revision: ws.revision,
          state_hash: ws.stateHash,
        }),
      )
    }

    socket.on('close', () => {
      subs?.delete(socket)
      if (subs && subs.size === 0) {
        workspaceSubscribers.delete(workspaceId)
      }
    })
  })

  server.on('upgrade', (req, socket, head) => {
    const rawUrl = req.url || '/'
    const parsedUrl = new URL(rawUrl, 'http://localhost')
    const match = parsedUrl.pathname.match(/^\/v1\/workspaces\/([^/]+)\/notify$/)
    if (!match) {
      socket.destroy()
      return
    }
    const workspaceId = decodeURIComponent(match[1])
    if (!store.workspaces.has(workspaceId)) {
      socket.write('HTTP/1.1 404 Not Found\r\n\r\n')
      socket.destroy()
      return
    }
    const token = parsedUrl.searchParams.get('token')
    if (token) {
      try {
        const claims = JSON.parse(Buffer.from(token, 'base64url').toString('utf8')) as { wid?: string }
        if (claims.wid && claims.wid !== workspaceId) {
          socket.write('HTTP/1.1 403 Forbidden\r\n\r\n')
          socket.destroy()
          return
        }
      } catch {
        socket.write('HTTP/1.1 401 Unauthorized\r\n\r\n')
        socket.destroy()
        return
      }
    }

    wss.handleUpgrade(req, socket, head, (wsConn) => {
      wss.emit('connection', wsConn, req, workspaceId)
    })
  })

  server.listen(PORT, '0.0.0.0', () => {
    console.log(`Bug Hunt CTF server listening on http://0.0.0.0:${PORT} (${IS_PROD ? 'production' : 'development'})`)
  })
}

startServer().catch((err) => {
  console.error('Failed to start server:', err)
  process.exit(1)
})
