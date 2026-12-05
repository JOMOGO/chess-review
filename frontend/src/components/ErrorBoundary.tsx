import { Component, type ErrorInfo, type ReactNode } from 'react'
import { Link } from 'react-router-dom'

/**
 * Catches a crash while a page renders (e.g. a game whose moves can't be
 * replayed) so the window shows a readable message instead of going blank.
 * It wraps the routes only: the navigation bar stays usable. Moving to
 * another page (`resetKey` changes) or "Try again" renders the page anew.
 */
export default class ErrorBoundary extends Component<
  { resetKey: string; dashboardHref: string; children: ReactNode },
  { error: Error | null }
> {
  state: { error: Error | null } = { error: null }

  static getDerivedStateFromError(error: unknown) {
    return { error: error instanceof Error ? error : new Error(String(error)) }
  }

  componentDidCatch(error: unknown, info: ErrorInfo) {
    console.error('Page crashed while rendering:', error, info.componentStack)
  }

  componentDidUpdate(prev: { resetKey: string }) {
    if (prev.resetKey !== this.props.resetKey && this.state.error) {
      this.setState({ error: null })
    }
  }

  render() {
    const { error } = this.state
    if (!error) return this.props.children
    return (
      <div
        className="rounded-lg border p-5 my-4 max-w-2xl"
        style={{ background: 'var(--bg-card)', borderColor: 'var(--danger, #b91c1c)' }}
      >
        <p className="font-semibold mb-1" style={{ color: 'var(--text-primary)' }}>
          This page ran into a problem and could not be shown.
        </p>
        <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>
          {error.message || 'An unexpected error occurred.'}
        </p>
        <p className="text-xs mt-2" style={{ color: 'var(--text-muted)' }}>
          Your games and analysis are not affected. Other pages still work.
        </p>
        <div className="flex gap-2 mt-4">
          <button
            onClick={() => this.setState({ error: null })}
            className="px-3 py-1.5 border rounded text-sm hover:border-indigo-500 transition-colors"
            style={{ borderColor: 'var(--border)', color: 'var(--text-secondary)', background: 'var(--bg-card)' }}
          >
            ↻ Try again
          </button>
          <Link
            to={this.props.dashboardHref}
            onClick={() => this.setState({ error: null })}
            className="px-3 py-1.5 bg-indigo-600 text-white rounded text-sm hover:bg-indigo-700"
          >
            Back to the dashboard
          </Link>
        </div>
      </div>
    )
  }
}
