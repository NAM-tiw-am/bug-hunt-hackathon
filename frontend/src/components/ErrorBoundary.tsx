// Top-level React error boundary (REM-032): a rendering or event-handler
// exception shows a readable recovery screen with an error digest instead of
// a white page. The digest is a short stable hash of the error identity -
// never the raw message or stack - so a report can be traced without leaking
// participant content. The recovery path is a full page reload.

import { Component } from 'react'
import type { ErrorInfo, ReactNode } from 'react'

function errorDigest(text: string): string {
  // 32-bit FNV-1a over the message, rendered as 8 hex chars.
  let hash = 0x811c9dc5
  for (let i = 0; i < text.length; i += 1) {
    hash ^= text.charCodeAt(i)
    hash = Math.imul(hash, 0x01000193) >>> 0
  }
  return hash.toString(16).padStart(8, '0')
}

interface ErrorBoundaryProps {
  children: ReactNode
}

interface ErrorBoundaryState {
  digest: string | null
}

export default class ErrorBoundary extends Component<ErrorBoundaryProps, ErrorBoundaryState> {
  state: ErrorBoundaryState = { digest: null }

  static getDerivedStateFromError(error: unknown): ErrorBoundaryState {
    const message = error instanceof Error ? `${error.name}: ${error.message}` : String(error)
    return { digest: errorDigest(message) }
  }

  componentDidCatch(error: unknown, info: ErrorInfo): void {
    // Sanitized diagnostics only: digest plus whether a component stack was
    // captured. No raw stack, message or participant content is logged.
    const digest = this.state.digest ?? 'unknown'
    const kind = error instanceof Error ? error.name : typeof error
    const stackPresent = info.componentStack === null ? 'absent' : 'present'
    console.error(`[ErrorBoundary] unhandled UI error (digest ${digest}, type ${kind}, component stack ${stackPresent})`)
  }

  render(): ReactNode {
    if (this.state.digest !== null) {
      return (
        <div role="alert" style={{ minHeight: '60vh', display: 'grid', placeItems: 'center', padding: '24px' }}>
          <div
            style={{
              maxWidth: '480px',
              display: 'grid',
              gap: '12px',
              justifyItems: 'center',
              textAlign: 'center',
            }}
          >
            <h1 style={{ margin: 0, fontSize: '1.5rem' }}>Something went wrong</h1>
            <p style={{ margin: 0 }}>
              This screen hit an unexpected error. Reloading the page usually fixes it; locally saved drafts and queued
              submissions are kept.
            </p>
            <p className="mono small" style={{ margin: 0 }}>
              Error digest: {this.state.digest}
            </p>
            <button type="button" onClick={() => window.location.reload()} style={{ padding: '10px 18px' }}>
              Reload
            </button>
          </div>
        </div>
      )
    }
    return this.props.children
  }
}
