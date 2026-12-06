import type { ReactNode } from 'react'
import type { HealthStatus, StartupPhase } from '../api/client'

const STEPS: Record<Exclude<StartupPhase, 'ready' | 'error'>, { title: string; detail: string }> = {
  starting: {
    title: 'Starting…',
    detail: 'Getting things ready.',
  },
  migrating: {
    title: 'Updating the database…',
    detail: 'After an update this can take a minute with many games. Please keep the app open.',
  },
  downloading_engine: {
    title: 'Downloading Stockfish…',
    detail: 'The chess engine is downloaded once. This can take a minute.',
  },
  starting_engine: {
    title: 'Starting Stockfish…',
    detail: 'Almost there.',
  },
}

// An older Stockfish is replaced by the release this version expects.
const UPDATING = {
  title: 'Updating Stockfish…',
  detail: 'A newer Stockfish is downloaded once and tested. If that fails, the current engine keeps working.',
}

/**
 * Shown instead of the pages while the backend is still starting up
 * (database migrations, Stockfish download/start). Every data request
 * would get a 503 until then. The parent polls /api/health and swaps this
 * out for the app once `startup` is 'ready'.
 */
export default function StartupScreen({ health, unreachable }: {
  health: HealthStatus | undefined
  unreachable: boolean
}) {
  if (health?.startup === 'error') {
    return (
      <Card>
        <p className="font-semibold mb-1 text-red-500">
          Chess Review could not start
        </p>
        <p className="text-sm" style={{ color: 'var(--text-primary)' }}>
          {health.startup_error || 'Something went wrong while preparing the database.'}
        </p>
        <p className="text-xs mt-3" style={{ color: 'var(--text-secondary)' }}>
          Close the app and start it again. Your games are not lost.
        </p>
      </Card>
    )
  }

  const step = health && health.startup === 'downloading_engine' && health.engine_updating
    ? UPDATING
    : health && health.startup !== 'ready'
    ? STEPS[health.startup]
    : unreachable
      ? { title: 'Connecting…', detail: 'Waiting for the app to respond.' }
      : STEPS.starting

  return (
    <Card>
      <div className="flex items-center gap-3">
        <span
          className="w-5 h-5 rounded-full border-2 border-indigo-500 border-t-transparent animate-spin shrink-0"
          aria-hidden
        />
        <div>
          <p className="font-semibold" style={{ color: 'var(--text-primary)' }}>{step.title}</p>
          <p className="text-xs mt-0.5" style={{ color: 'var(--text-secondary)' }}>{step.detail}</p>
        </div>
      </div>
    </Card>
  )
}

function Card({ children }: { children: ReactNode }) {
  return (
    <div className="flex justify-center pt-24">
      <div
        className="rounded-lg border p-5 w-full max-w-md"
        style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
        role="status"
      >
        {children}
      </div>
    </div>
  )
}
