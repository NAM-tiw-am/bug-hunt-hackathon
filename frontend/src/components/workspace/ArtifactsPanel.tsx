// My artifacts panel for the levels 3 and 4 workspace (REM-045 frontend wiring).
//
// The workspace previously called only POST /v1/uploads: artifacts could be
// staged but never listed, re-checked or removed, which left the
// ARTIFACT_QUOTA_EXCEEDED state a dead end and kept the staged-artifact chip
// in page-local state that a reload wiped. This panel links the three
// remaining lifecycle endpoints from backend/app/routers/levels.py:
//   GET /v1/uploads                 the list, lifecycle chips, quota line
//   GET /v1/uploads/{artifact_id}    per-row Refresh status patches
//   DELETE /v1/uploads/{artifact_id} staged rows only, behind the ConfirmModal
//                                    fence; deletion frees team quota
//
// The panel is on-demand on purpose: its query is armed with enabled: open,
// so zero artifact requests fire until the participant opens it and the
// workspace's pinned load contract (exactly the three session GETs, asserted
// by tests/render/level_workspace.test.mjs) is unchanged. A fresh upload
// bumps refreshTick so an open panel re-reads server truth, and "Use for
// submission" on a staged row restores it as the submit target, closing the
// reload hole.

import { useState } from 'react'
import type { JSX } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ApiRequestError } from '../../lib/api'
import { deleteArtifact, fetchArtifactStatus, fetchArtifacts } from '../../lib/api-levels'
import type { ArtifactStatus, ArtifactSummary } from '../../lib/api-levels'
import { fmtBytes, fmtDateTime } from '../../lib/format'
import { Button, Chip, EmptyState, ErrorBanner, LoadingLine } from '../../ui/components'
import { ConfirmModal } from '../event/ConfirmModal'
import './editable.css'

/** Chip tone per artifact lifecycle; the server status word renders verbatim. */
const ARTIFACT_TONES: Record<ArtifactStatus, 'signal' | 'ok' | 'info' | 'muted'> = {
  staged: 'signal',
  submitted: 'ok',
  used: 'info',
  abandoned: 'muted',
}

export function ArtifactsPanel(props: {
  /** The list query stays disarmed (enabled: open) until the panel is opened. */
  open: boolean
  /** Current level; only its staged rows can become this level's submit target. */
  levelNo: number
  /** Bumped by the page after a fresh upload so an open panel re-reads server truth. */
  refreshTick: number
  /** artifact_id of the artifact currently chosen as the submit target, or null. */
  submitTargetId: string | null
  /** Restore a staged row as the submit target (the reload-hole fix). */
  onUseForSubmission: (artifact: ArtifactSummary) => void
  /** A deleted artifact can no longer be the submit target. */
  onDeleted: (artifactId: string) => void
}): JSX.Element | null {
  const { open, levelNo, refreshTick, submitTargetId, onUseForSubmission, onDeleted } = props
  const queryClient = useQueryClient()

  const artifactsQ = useQuery({
    queryKey: ['artifacts', refreshTick],
    queryFn: () => fetchArtifacts(),
    // Zero requests until the panel is opened: the workspace load contract
    // (exactly the three session GETs) must stay untouched.
    enabled: open,
    retry: false,
    staleTime: 0,
    gcTime: 0,
  })

  // Row-level status patches from GET /v1/uploads/{artifact_id}. A new list
  // payload is server truth, so local patches (and a stale row error) reset
  // with it. The reset adjusts state during render — the React-documented
  // "reset when a prop changes" pattern — rather than in an effect, which
  // would trip react(set-state-in-effect) and skip compiler optimization.
  const [overrides, setOverrides] = useState<Record<string, ArtifactSummary>>({})
  const [rowError, setRowError] = useState<{ artifactId: string; err: ApiRequestError } | null>(null)
  const [lastListData, setLastListData] = useState(artifactsQ.data)
  if (lastListData !== artifactsQ.data) {
    setLastListData(artifactsQ.data)
    setOverrides({})
    setRowError(null)
  }

  // Per-row in-flight tracking: one hanging status read must not block
  // checking another row, so each row's Refresh control disables only itself.
  const [refreshingIds, setRefreshingIds] = useState<ReadonlySet<string>>(new Set())
  const [pendingDelete, setPendingDelete] = useState<ArtifactSummary | null>(null)
  const [deleting, setDeleting] = useState(false)
  const [deleteError, setDeleteError] = useState<ApiRequestError | null>(null)

  if (!open) return null

  const rows = artifactsQ.data?.artifacts ?? []
  const used = artifactsQ.data?.used_bytes ?? 0
  const quota = artifactsQ.data?.quota_bytes ?? 0

  async function refreshRow(artifactId: string) {
    setRowError(null)
    setRefreshingIds((prev) => new Set(prev).add(artifactId))
    try {
      const fresh = await fetchArtifactStatus(artifactId)
      setOverrides((prev) => ({ ...prev, [artifactId]: fresh }))
    } catch (err) {
      const apiErr =
        err instanceof ApiRequestError
          ? err
          : new ApiRequestError({
              code: 'REFRESH_FAILED',
              serverMessage: 'The artifact status could not be refreshed. Try again.',
              status: 0,
              network: true,
            })
      // The failed id rides with the error so Retry re-runs this row's own
      // status read instead of refetching the whole list.
      setRowError({ artifactId, err: apiErr })
    } finally {
      setRefreshingIds((prev) => {
        const next = new Set(prev)
        next.delete(artifactId)
        return next
      })
    }
  }

  async function confirmDelete() {
    const target = pendingDelete
    if (!target) return
    setDeleting(true)
    setDeleteError(null)
    try {
      await deleteArtifact(target.artifact_id)
      setPendingDelete(null)
      onDeleted(target.artifact_id)
      // The freed quota and the row removal both come from server truth.
      void queryClient.invalidateQueries({ queryKey: ['artifacts'] })
    } catch (err) {
      if (err instanceof ApiRequestError) setDeleteError(err)
      else
        setDeleteError(
          new ApiRequestError({
            code: 'DELETE_FAILED',
            serverMessage: 'The artifact could not be deleted. Try again.',
            status: 0,
            network: true,
          }),
        )
    } finally {
      setDeleting(false)
    }
  }

  return (
    <div className="art-panel" role="region" aria-label="My artifacts">
      <div className="art-head">
        <span className="overline">My artifacts</span>
        <span className="small muted">{`Team storage: ${fmtBytes(used)} of ${fmtBytes(quota)} used`}</span>
        {used >= quota && <Chip tone="danger" title="The team artifact quota is fully used">quota full</Chip>}
      </div>
      {artifactsQ.isPending && <LoadingLine label="Loading artifacts" />}
      {artifactsQ.isError && (
        <ErrorBanner error={artifactsQ.error} title="Could not load artifacts" onRetry={() => void artifactsQ.refetch()} />
      )}
      {rowError && (
        <ErrorBanner
          error={rowError.err}
          title="Could not refresh this artifact"
          onRetry={() => void refreshRow(rowError.artifactId)}
        />
      )}
      {artifactsQ.data && rows.length === 0 && (
        <EmptyState
          title="No artifacts yet"
          note="Staged .zip, .diff and .patch files from Upload artifact appear here with their lifecycle status."
        />
      )}
      {rows.length > 0 && (
        <div className="stack">
          {rows.map((row) => {
            const artifact = overrides[row.artifact_id] ?? row
            const staged = artifact.status === 'staged'
            const isTarget = artifact.artifact_id === submitTargetId
            const wrongLevel = artifact.level_no !== levelNo
            return (
              <div key={artifact.artifact_id} className="art-row">
                <span className="art-main">
                  <span className="mono" title={artifact.artifact_id}>
                    {artifact.filename}
                  </span>
                  <span className="small muted">
                    {`L${artifact.level_no} · ${artifact.kind} · ${fmtBytes(artifact.size_bytes)} · ${fmtDateTime(artifact.created_at)}`}
                  </span>
                </span>
                <Chip tone={ARTIFACT_TONES[artifact.status]} title={`Lifecycle: ${artifact.status}`}>
                  {artifact.status}
                </Chip>
                {isTarget ? (
                  <Chip tone="ok" title="This artifact is the current submit target">
                    submit target
                  </Chip>
                ) : (
                  staged && (
                    <Button
                      size="sm"
                      onClick={() => onUseForSubmission(artifact)}
                      disabled={wrongLevel}
                      title={wrongLevel ? `Staged for level ${artifact.level_no}; it cannot be this level's submission` : 'Make this staged artifact the submit target'}
                    >
                      Use for submission
                    </Button>
                  )
                )}
                <Button
                  size="sm"
                  onClick={() => void refreshRow(artifact.artifact_id)}
                  disabled={refreshingIds.has(artifact.artifact_id)}
                >
                  {refreshingIds.has(artifact.artifact_id) ? 'Refreshing...' : 'Refresh status'}
                </Button>
                {staged && (
                  <Button
                    size="sm"
                    variant="danger"
                    onClick={() => {
                      setPendingDelete(artifact)
                      setDeleteError(null)
                    }}
                  >
                    Delete
                  </Button>
                )}
              </div>
            )
          })}
        </div>
      )}
      <ConfirmModal
        open={pendingDelete !== null}
        title="Delete this staged artifact?"
        confirmLabel={deleting ? 'Deleting...' : 'Delete'}
        cancelLabel="Keep it"
        confirmVariant="danger"
        busy={deleting}
        onConfirm={() => void confirmDelete()}
        onCancel={() => {
          if (!deleting) {
            setPendingDelete(null)
            setDeleteError(null)
          }
        }}
      >
        {pendingDelete && (
          <div style={{ display: 'grid', gap: 8 }}>
            <span className="mono">{pendingDelete.filename}</span>
            <span className="small muted">{`${fmtBytes(pendingDelete.size_bytes)} · staged for level ${pendingDelete.level_no}`}</span>
            <span className="small">
              Deleting removes the stored file and its record, and recovers this much team quota. Submitted artifacts stay
              on file for evaluation and cannot be deleted.
            </span>
            {deleteError && <ErrorBanner error={deleteError} title="Could not delete the artifact" />}
          </div>
        )}
      </ConfirmModal>
    </div>
  )
}
