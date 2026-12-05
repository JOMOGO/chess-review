import { isApiError } from '../api/client'

/**
 * The one way a failed data query is shown. Pages use the full version as
 * an early return (`if (query.isError) return <QueryError ... />`); lists
 * inside a page (drill-downs, example lists) use `compact`. Pass `onRetry`
 * (usually `query.refetch`) for a "Try again" button.
 *
 * "No data" messages are for successful queries that really returned
 * nothing; a failed query always lands here, so a backend error never reads
 * as "nothing found".
 */
export default function QueryError({
  message,
  error,
  onRetry,
  compact = false,
}: {
  message?: string
  error?: unknown
  onRetry?: () => void
  compact?: boolean
}) {
  const detail = error instanceof Error ? error.message : null
  const hint = hintFor(error)

  if (compact) {
    return (
      <div className="px-3 pb-3 text-xs">
        <p className="text-red-400">
          {message ?? 'Could not load this list.'}
          {detail && <span style={{ color: 'var(--text-muted)' }}> {detail}</span>}
        </p>
        {onRetry && <RetryButton onClick={onRetry} small />}
      </div>
    )
  }

  return (
    <div
      className="rounded-lg border p-4 my-4"
      style={{
        background: 'var(--bg-card)',
        borderColor: 'var(--danger, #b91c1c)',
        color: 'var(--text-primary)',
      }}
    >
      <p className="font-semibold mb-1">
        {message ?? 'Something went wrong loading this view.'}
      </p>
      {detail && (
        <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>
          {detail}
        </p>
      )}
      {hint && (
        <p className="text-xs mt-2" style={{ color: 'var(--text-muted)' }}>
          {hint}
        </p>
      )}
      {onRetry && <RetryButton onClick={onRetry} />}
    </div>
  )
}

// What the user can do about it; nothing when the message says it all.
function hintFor(error: unknown): string | null {
  if (!isApiError(error)) return null
  if (error.status === 0 || error.status === 503) return null  // the message already says what to do
  if (error.status >= 500) {
    return 'Details are in chess_review.log in the app data folder (%LOCALAPPDATA%\\ChessReview).'
  }
  return null
}

function RetryButton({ onClick, small = false }: { onClick: () => void; small?: boolean }) {
  return (
    <button
      onClick={onClick}
      className={`${small ? 'mt-1 px-2 py-0.5' : 'mt-3 px-3 py-1'} border rounded text-xs
                 hover:border-indigo-500 transition-colors`}
      style={{ borderColor: 'var(--border)', color: 'var(--text-secondary)', background: 'var(--bg-card)' }}
    >
      ↻ Try again
    </button>
  )
}
