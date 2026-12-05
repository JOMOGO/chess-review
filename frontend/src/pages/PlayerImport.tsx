import { useState } from 'react'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { useMutation } from '@tanstack/react-query'
import { createPlayer, isApiError, startImport, USERNAME_PATTERN } from '../api/client'
import { setStoredPlayer, setStoredImport } from '../lib/storage'
import { useStoredPlayer } from '../lib/usePlayerData'

// Set by the dashboard when the stored player turned out to be gone from
// the database (it then clears the stored player and comes here).
interface ImportPageState {
  playerGone?: boolean
  username?: string
}

export default function PlayerImport() {
  const location = useLocation()
  const navState = (location.state ?? null) as ImportPageState | null
  const current = useStoredPlayer()
  const [username, setUsername] = useState(() => navState?.username ?? '')
  // A problem with the name itself (shape, or unknown on chess.com).
  const [fieldError, setFieldError] = useState<string | null>(null)
  // chess.com could not be reached to check the name: the user may go on.
  const [unverified, setUnverified] = useState<string | null>(null)
  const navigate = useNavigate()

  // Nothing is stored until chess.com has confirmed the name (or the user
  // chose to go on without that check) and the import has started, so a
  // typo leaves nothing behind.
  const importMutation = useMutation({
    mutationFn: async ({ name, allowUnverified }: { name: string; allowUnverified: boolean }) => {
      const player = await createPlayer(name, { allowUnverified })
      const { job_id } = await startImport(player.id)
      setStoredPlayer({ id: player.id, username: player.username })
      setStoredImport({ playerId: player.id, jobId: job_id })
      return player
    },
    onSuccess: (player) => {
      navigate(`/players/${player.id}`)
    },
    onError: (e) => {
      if (isApiError(e, 422)) setFieldError(e.message)
      else if (isApiError(e, 502)) setUnverified(e.message)
    },
  })

  const submit = (allowUnverified = false) => {
    const name = username.trim()
    setFieldError(null)
    setUnverified(null)
    if (!name) return
    if (!USERNAME_PATTERN.test(name)) {
      setFieldError(
        "A chess.com username has only letters, digits, '_' and '-' (no spaces).",
      )
      return
    }
    importMutation.mutate({ name, allowUnverified })
  }

  // Errors other than "unknown name" / "chess.com unreachable", e.g. the
  // backend itself failing.
  const otherError = importMutation.isError
    && !isApiError(importMutation.error, 422)
    && !isApiError(importMutation.error, 502)
    ? importMutation.error.message
    : null

  return (
    <div className="flex flex-col items-center justify-center min-h-[60vh]">
      <div className="text-6xl mb-4">♚</div>
      <h1 className="text-4xl font-bold mb-2" style={{ color: 'var(--text-primary)' }}>Chess Review</h1>
      <p className="mb-8" style={{ color: 'var(--text-secondary)' }}>
        Analyze your chess.com games and find systemic weaknesses
      </p>

      {navState?.playerGone && (
        <p className="mb-4 text-sm max-w-md text-center" style={{ color: 'var(--text-secondary)' }}>
          The player you used last is no longer in the local database. Enter a
          chess.com username to import your games again.
        </p>
      )}

      <div className="flex gap-3 mb-2">
        <input
          type="text"
          aria-label="chess.com username"
          aria-invalid={fieldError ? true : undefined}
          aria-describedby={fieldError ? 'player-import-error' : undefined}
          placeholder="chess.com username"
          value={username}
          onChange={(e) => {
            setUsername(e.target.value)
            setFieldError(null)
            setUnverified(null)
          }}
          onKeyDown={(e) => e.key === 'Enter' && submit()}
          className={`px-4 py-2.5 rounded-lg border focus:outline-none w-72 ${
            fieldError ? 'border-red-500' : 'focus:border-indigo-500'
          }`}
          style={{
            background: 'var(--bg-card)',
            borderColor: fieldError ? undefined : 'var(--border)',
            color: 'var(--text-primary)',
          }}
          disabled={importMutation.isPending}
        />
        <button
          onClick={() => submit()}
          disabled={!username.trim() || importMutation.isPending}
          className="px-6 py-2.5 bg-indigo-600 text-white rounded-lg font-medium
                     hover:bg-indigo-700 disabled:opacity-50 disabled:cursor-not-allowed"
        >
          {importMutation.isPending ? 'Checking chess.com…' : 'Import & Analyze'}
        </button>
      </div>

      <div className="w-full max-w-md min-h-[1.5rem] text-sm text-center">
        {fieldError && <p id="player-import-error" role="alert" className="text-red-400">{fieldError}</p>}

        {unverified && (
          <div className="mt-2 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-left">
            <p className="text-amber-400">⚠ {unverified}</p>
            <p className="text-xs mt-1" style={{ color: 'var(--text-secondary)' }}>
              The username could not be checked. You can continue anyway; if it
              doesn&apos;t exist, the import will say so.
            </p>
            <button
              onClick={() => submit(true)}
              disabled={importMutation.isPending}
              className="mt-2 px-3 py-1 border rounded text-xs hover:border-indigo-500
                         disabled:opacity-40 transition-colors"
              style={{ borderColor: 'var(--border)', color: 'var(--text-secondary)' }}
            >
              Continue anyway
            </button>
          </div>
        )}

        {otherError && <p className="text-red-400">{otherError}</p>}
      </div>

      {current && (
        <Link
          to={`/players/${current.id}`}
          className="mt-6 text-sm hover:text-indigo-400"
          style={{ color: 'var(--text-secondary)' }}
        >
          ← Back to {current.username}
        </Link>
      )}
    </div>
  )
}
