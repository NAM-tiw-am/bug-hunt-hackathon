import { useMemo, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { keepPreviousData, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, ApiRequestError } from '../../lib/api'
import type { ReviewQueueItem } from '../../lib/types'
import { fmtDateTime } from '../../lib/format'
import { Chip, EmptyState, ErrorBanner, LoadingShell, Panel, StatusChip } from '../../ui/components'
import { FlagIcon } from '../../ui/icons'

// REM-012 fallout: GET /v1/review/queue now answers
//   { items: [...], next_cursor: string | null, total: number }
// instead of the unbounded {queue}. The page keeps its filters (they remain
// client-side facets over the fetched pages) and pages through the list via
// next_cursor.

interface ReviewQueueResponse {
  items: ReviewQueueItem[]
  next_cursor: string | null
  total: number
}

const PAGE_SIZE = 20

export default function ReviewQueue() {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const [filter, setFilter] = useState<'all' | 'open' | 'claimed' | 'mine'>('all')
  const [claimError, setClaimError] = useState<{ id: string; message: string } | null>(null)
  const [claiming, setClaiming] = useState<string | null>(null)
  const [cursor, setCursor] = useState<string | null>(null)

  const q = useQuery({
    queryKey: ['review-queue', cursor],
    queryFn: () =>
      api<ReviewQueueResponse>(`/v1/review/queue${cursor === null ? '' : `?cursor=${encodeURIComponent(cursor)}&limit=${PAGE_SIZE}`}`),
    // REM-055: the desk poll backs off while the tab is hidden (background
    // refetches are skipped) and keeps the previous page on a failed tick.
    refetchInterval: (query) => ((query.state.data as ReviewQueueResponse | undefined)?.items.length === 0 ? 15_000 : 8_000),
    refetchIntervalInBackground: false,
    placeholderData: keepPreviousData,
    staleTime: 2_000,
  })

  const items = q.data?.items ?? []
  const total = q.data?.total ?? 0
  const nextCursor = q.data?.next_cursor ?? null

  const rows = useMemo(() => {
    if (filter === 'open') return items.filter((r) => r.status === 'open')
    if (filter === 'claimed') return items.filter((r) => r.status === 'claimed')
    if (filter === 'mine') return items.filter((r) => r.claimed_by_me)
    return items
  }, [items, filter])

  // Counts describe the fetched page plus the server total; the header uses
  // the server's `total` so the queue size stays truthful across pages.
  const counts = useMemo(
    () => ({
      total,
      open: items.filter((r) => r.status === 'open').length,
      claimed: items.filter((r) => r.status === 'claimed').length,
      mine: items.filter((r) => r.claimed_by_me).length,
    }),
    [items, total],
  )

  async function claim(item: ReviewQueueItem) {
    setClaiming(item.review_item_id)
    setClaimError(null)
    try {
      await api<{ ok: boolean }>(`/v1/review/items/${item.review_item_id}/claim`, { method: 'POST' })
      await queryClient.invalidateQueries({ queryKey: ['review-queue'] })
      navigate(`/review/items/${item.review_item_id}`)
    } catch (err) {
      if (err instanceof ApiRequestError) {
        const detail = typeof err.details.claim === 'string' ? err.details.claim : err.serverMessage
        setClaimError({ id: item.review_item_id, message: detail })
      } else {
        setClaimError({ id: item.review_item_id, message: 'Claim failed unexpectedly.' })
      }
    } finally {
      setClaiming(null)
    }
  }

  return (
    <div className="stack-lg">
      <header style={{ display: 'grid', gap: 8 }}>
        <span className="exhibit-num">REVIEW QUEUE</span>
        <h1 className="display" style={{ margin: 0, fontSize: 'clamp(1.6rem, 4vw, 2.4rem)' }}>Reports awaiting review</h1>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          <Chip tone="muted">{counts.total} in queue</Chip>
          <Chip tone="signal">{counts.open} open on this page</Chip>
          <Chip tone="info">{counts.claimed} claimed on this page</Chip>
          <Chip tone="ok">{counts.mine} claimed by you</Chip>
        </div>
        <p className="muted small" style={{ maxWidth: '74ch' }}>
          Claims hold for 10 minutes before the item returns to the open pool. Participant content arrives as plain
          text only; the review desk never renders it as rich markup.
        </p>
      </header>

      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
        <span className="overline">Filter</span>
        {(['all', 'open', 'claimed', 'mine'] as const).map((f) => (
          <button
            key={f}
            className={`chip ${filter === f ? 'chip-tone-signal' : 'chip-tone-muted'}`}
            style={{ cursor: 'pointer', background: 'none' }}
            onClick={() => {
              setFilter(f)
              setCursor(null)
            }}
            aria-pressed={filter === f}
          >
            {f === 'mine' ? 'mine' : f}
          </button>
        ))}
        {q.isFetching && <span className="muted small">refreshing...</span>}
        {q.isError && <span className="muted small">last refresh failed; retrying automatically</span>}
      </div>

      {q.isLoading && <LoadingShell label="Loading queue" />}

      {q.isError && !q.data && <ErrorBanner error={q.error} onRetry={() => void q.refetch()} />}

      {q.data && rows.length === 0 && (
        <EmptyState
          title={filter === 'all' ? 'Queue is empty' : 'No items match this filter'}
          note="New review items appear here as participants file reports. The list refreshes automatically."
          action={<Chip tone="muted">polling active</Chip>}
        />
      )}

      {q.data && rows.length > 0 && (
        <Panel exhibit="EX-01" title={`Queue, ${rows.length} of ${counts.total} items`}>
          <div className="table-scroll">
            <table className="table">
              <caption className="sr-only">Review queue</caption>
              <thead>
                <tr>
                  <th scope="col">Received</th>
                  <th scope="col">Kind</th>
                  <th scope="col">Title</th>
                  <th scope="col">Location</th>
                  <th scope="col">Category</th>
                  <th scope="col">Status</th>
                  <th scope="col">Action</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((item) => (
                  <tr key={item.review_item_id}>
                    <td className="mono small">{fmtDateTime(item.received_at)}</td>
                    <td>
                      {item.kind === 'ctf_flag' ? (
                        <span style={{ display: 'inline-flex', gap: 5, alignItems: 'center' }}>
                          <FlagIcon size={12} /> flag
                        </span>
                      ) : (
                        'report'
                      )}
                    </td>
                    <td style={{ minWidth: 180 }}>{item.title}</td>
                    <td className="mono small">
                      {item.file_path ? `${item.file_path}:${item.line_range[0] ?? ''}-${item.line_range[1] ?? ''}` : ''}
                    </td>
                    <td className="small">{item.category?.replaceAll('_', ' ') ?? ''}</td>
                    <td>
                      <span style={{ display: 'inline-flex', gap: 6, flexWrap: 'wrap' }}>
                        <StatusChip value={item.status} />
                        {item.claimed_by_me && <Chip tone="ok">yours</Chip>}
                      </span>
                    </td>
                    <td>
                      <span style={{ display: 'inline-flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                        {item.status === 'open' ? (
                          <button className="btn btn-sm" disabled={claiming === item.review_item_id} onClick={() => void claim(item)}>
                            {claiming === item.review_item_id ? 'Claiming' : 'Claim'}
                          </button>
                        ) : (
                          <Link className="btn btn-sm" to={`/review/items/${item.review_item_id}`}>
                            Open
                          </Link>
                        )}
                        {claimError?.id === item.review_item_id && (
                          <span className="field-error" role="alert">{claimError.message}</span>
                        )}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div style={{ display: 'flex', gap: 8, alignItems: 'center', marginTop: 12, flexWrap: 'wrap' }}>
            <button type="button" className="btn btn-sm" disabled={cursor === null} onClick={() => setCursor(null)}>
              First page
            </button>
            <button type="button" className="btn btn-sm" disabled={nextCursor === null} onClick={() => nextCursor && setCursor(nextCursor)}>
              Next page
            </button>
            <span className="muted small">
              {cursor === null ? 'Showing the newest items.' : 'Showing the next page of items.'}{' '}
              {nextCursor === null ? 'End of the queue.' : `${counts.total} items total.`}
            </span>
          </div>
        </Panel>
      )}
    </div>
  )
}
