import { Link } from 'react-router-dom'
import { getStoredPlayer } from '../lib/storage'

/** Catch-all route: an address the app doesn't know. */
export default function NotFound() {
  const saved = getStoredPlayer()
  return (
    <div className="flex flex-col items-center justify-center min-h-[40vh] text-center">
      <p className="text-4xl mb-3" aria-hidden>♘</p>
      <h1 className="text-2xl font-bold mb-2" style={{ color: 'var(--text-primary)' }}>
        Page not found
      </h1>
      <p className="mb-5" style={{ color: 'var(--text-secondary)' }}>
        There is no page at this address.
      </p>
      <Link
        to={saved ? `/players/${saved.id}` : '/'}
        className="btn-primary"
      >
        {saved ? 'Back to the dashboard' : 'Go to the start page'}
      </Link>
    </div>
  )
}
