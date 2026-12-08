import { useEffect, useRef, useState } from 'react'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  createPlayer, isApiError, listPlayers, startImport, USERNAME_PATTERN,
  type PlayerSummary, type Provider,
} from '../api/client'
import { setStoredPlayer, setStoredImport, storedPlayerOf } from '../lib/storage'
import { useStoredPlayer } from '../lib/usePlayerData'
import {
  isProvider, otherProvider, playerProviders, providerName, providersName, PROVIDERS,
} from '../lib/provider'
import { formatDate } from '../lib/format'
import { BackIcon } from '../lib/icons'
import SegmentedControl from '../components/SegmentedControl'
import QueryError from '../components/QueryError'
import { LoadingRegion, SkeletonCard, SkeletonText } from '../components/Skeleton'

// Set by the dashboard when the stored player turned out to be gone from
// the database (it then clears the stored player and comes here). The
// provider is absent for players stored before Lichess import existed.
interface ImportPageState {
  playerGone?: boolean
  username?: string
  provider?: string
  // Set by Settings after the user removed a player (the backup made first).
  removed?: { username: string; backupPath: string | null }
}

const SOURCE_OPTIONS = PROVIDERS.map((p) => ({ value: p, label: providerName(p) }))

export default function PlayerImport() {
  const location = useLocation()
  const navState = (location.state ?? null) as ImportPageState | null
  const navProvider = navState?.provider
  const goneProvider = isProvider(navProvider) ? navProvider : null
  const current = useStoredPlayer()
  const [provider, setProvider] = useState<Provider>(() => goneProvider ?? 'chesscom')
  const [username, setUsername] = useState(() => navState?.username ?? '')
  // A problem with the name itself (shape, or unknown/closed at the source).
  const [fieldError, setFieldError] = useState<string | null>(null)
  // The source could not be reached to check the name: the user may go on.
  const [unverified, setUnverified] = useState<string | null>(null)
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const source = providerName(provider)

  // Nothing is stored until the source has confirmed the name (or the user
  // chose to go on without that check) and the import has started, so a
  // typo leaves nothing behind.
  const importMutation = useMutation({
    mutationFn: async ({ name, chosen, allowUnverified }: {
      name: string
      chosen: Provider
      allowUnverified: boolean
    }) => {
      const player = await createPlayer(name, { provider: chosen, allowUnverified })
      const { job_id } = await startImport(player.id)
      setStoredPlayer(storedPlayerOf(player))
      setStoredImport({ playerId: player.id, jobId: job_id })
      return player
    },
    onSuccess: (player) => {
      navigate(`/players/${player.id}`)
    },
    // Also after a failed start: the player may have been created already.
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: ['players'] })
    },
    onError: (e) => {
      if (isApiError(e, 422)) setFieldError(e.message)
      else if (isApiError(e, 502)) setUnverified(e.message)
    },
  })

  const clearMessages = () => {
    setFieldError(null)
    setUnverified(null)
  }

  const submit = (allowUnverified = false) => {
    const name = username.trim()
    clearMessages()
    if (!name) return
    if (!USERNAME_PATTERN.test(name)) {
      setFieldError(
        `A ${source} username has only letters, digits, '_' and '-' (no spaces).`,
      )
      return
    }
    importMutation.mutate({ name, chosen: provider, allowUnverified })
  }

  // Errors other than "unknown name" / "source unreachable", e.g. the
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
      <p className="mb-8 text-center" style={{ color: 'var(--text-secondary)' }}>
        Analyze your chess.com or Lichess games and find systemic weaknesses
      </p>

      {navState?.playerGone && (
        <p className="mb-4 text-sm max-w-md text-center" style={{ color: 'var(--text-secondary)' }}>
          The player you used last is no longer in the local database. Enter
          {goneProvider ? ` a ${providerName(goneProvider)}` : ' the'} username
          to import your games again.
        </p>
      )}

      {navState?.removed && <RemovedNotice {...navState.removed} />}

      <div className="mb-3">
        <SegmentedControl
          label="Where your games are"
          size="md"
          options={SOURCE_OPTIONS}
          value={provider}
          disabled={importMutation.isPending}
          onChange={(p) => {
            setProvider(p)
            clearMessages()
            importMutation.reset()
          }}
        />
      </div>

      {/* The field takes what the button leaves, up to its old 18rem, so
          the pair fits a 400 px window and looks as before when wider. */}
      <div className="flex justify-center gap-3 mb-2 w-full">
        <input
          type="text"
          aria-label={`${source} username`}
          aria-invalid={fieldError ? true : undefined}
          aria-describedby={fieldError ? 'player-import-error' : undefined}
          placeholder={`${source} username`}
          value={username}
          onChange={(e) => {
            setUsername(e.target.value)
            clearMessages()
          }}
          onKeyDown={(e) => e.key === 'Enter' && submit()}
          className={`px-4 py-2.5 rounded-lg border focus:outline-none flex-1 min-w-0 max-w-72 ${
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
          className="btn-primary shrink-0 whitespace-nowrap"
        >
          {importMutation.isPending ? `Checking ${source}…` : 'Import & Analyze'}
        </button>
      </div>

      <div className="w-full max-w-md min-h-[1.5rem] text-sm text-center">
        {fieldError && <p id="player-import-error" role="alert" className="text-red-400">{fieldError}</p>}

        {unverified && (
          <div className="mt-2 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-left">
            <p className="text-amber-400">⚠ {unverified}</p>
            <p className="text-xs mt-1" style={{ color: 'var(--text-secondary)' }}>
              The username could not be checked on {source}. You can continue
              anyway; if it doesn&apos;t exist, the import will say so.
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

      {/* Someone who already has a player and also plays on the other site
          links that account to it, instead of making a second player. */}
      {current && playerProviders(current).length === 1 && (
        <p className="mt-4 w-full max-w-md text-xs text-center" style={{ color: 'var(--text-muted)' }}>
          Also play on {providerName(otherProvider(playerProviders(current)[0]))}? Link that
          account to {current.username} in{' '}
          <Link to="/settings" className="text-indigo-400 hover:text-indigo-300">Settings</Link>,
          so every statistic counts both, instead of adding it here as a new player.
        </p>
      )}

      {current && (
        <Link
          to={`/players/${current.id}`}
          className="mt-6 text-sm hover:text-indigo-400 inline-flex items-center gap-1"
          style={{ color: 'var(--text-secondary)' }}
        >
          <BackIcon aria-hidden className="size-4 shrink-0" />
          Back to {current.username}
        </Link>
      )}

      <KnownPlayers currentId={current?.id} />
    </div>
  )
}

// What the removal of a player did (Settings → Remove player brings the user
// here). It takes the focus, so a screen reader reads it after the move.
function RemovedNotice({ username, backupPath }: { username: string; backupPath: string | null }) {
  const ref = useRef<HTMLParagraphElement>(null)
  useEffect(() => { ref.current?.focus() }, [])
  return (
    <p ref={ref} tabIndex={-1} role="status"
      className="mb-4 text-sm max-w-md text-center focus:outline-none"
      style={{ color: 'var(--text-secondary)' }}>
      Removed the player <strong style={{ color: 'var(--text-primary)' }}>{username}</strong> and
      all its data.{' '}
      {backupPath
        ? <>The database as it was before is saved as <code className="[overflow-wrap:anywhere]">{backupPath}</code>.</>
        : null}
    </p>
  )
}

// The players already in the local database. Opening one makes it the
// active player and shows its dashboard; it does not start an import
// (the check for new games when the app opens, or Force import on the
// Settings page, does that).
const KNOWN_PLAYERS_BOX = 'mt-10 w-full max-w-md'

function KnownPlayers({ currentId }: { currentId: string | undefined }) {
  const query = useQuery({ queryKey: ['players'], queryFn: listPlayers })

  if (query.isLoading) {
    return (
      <LoadingRegion label="Loading players…" className={KNOWN_PLAYERS_BOX}>
        <SkeletonText className="text-xs w-32 mb-2" />
        <div className="space-y-1.5">
          {[0, 1].map((i) => (
            <SkeletonCard key={i} className="px-3 py-2">
              <SkeletonText className="text-sm w-48" />
              <SkeletonText className="text-xs w-60 mt-0.5" />
            </SkeletonCard>
          ))}
        </div>
      </LoadingRegion>
    )
  }
  if (query.isError) {
    return (
      <div className="mt-10 w-full max-w-md">
        <QueryError
          compact
          message="Could not load the players in this app."
          error={query.error}
          onRetry={() => query.refetch()}
        />
      </div>
    )
  }
  const players = query.data ?? []
  if (players.length === 0) return null

  return (
    <section className={KNOWN_PLAYERS_BOX} aria-labelledby="known-players-heading">
      <h2
        id="known-players-heading"
        className="text-xs uppercase tracking-wide mb-2"
        style={{ color: 'var(--text-muted)' }}
      >
        Players in this app
      </h2>
      <ul className="space-y-1.5">
        {players.map((p) => (
          <li key={p.id}>
            <KnownPlayerRow player={p} isCurrent={p.id === currentId} />
          </li>
        ))}
      </ul>
    </section>
  )
}

function KnownPlayerRow({ player, isCurrent }: { player: PlayerSummary; isCurrent: boolean }) {
  const games = `${player.game_count.toLocaleString()} game${player.game_count === 1 ? '' : 's'}`
  const analyzed = player.game_count > 0 ? ` · ${player.analyzed_count.toLocaleString()} analyzed` : ''
  const lastImport = player.last_imported_at
    ? `last import ${formatDate(player.last_imported_at)}`
    : 'not imported yet'
  return (
    <Link
      to={`/players/${player.id}`}
      onClick={() => setStoredPlayer(storedPlayerOf(player))}
      aria-current={isCurrent ? 'true' : undefined}
      className="block rounded-lg border px-3 py-2 hover:border-indigo-500 transition-colors"
      style={{
        background: 'var(--bg-card)',
        borderColor: isCurrent ? 'var(--focus-ring)' : 'var(--border)',
      }}
    >
      <span className="flex items-baseline justify-between gap-2">
        <span className="truncate text-sm" style={{ color: 'var(--text-primary)' }}>
          {player.username}{' '}
          <span className="text-xs" style={{ color: 'var(--text-secondary)' }}>
            <span className="sr-only">on </span>{providersName(playerProviders(player))}
          </span>
        </span>
        {isCurrent && (
          <span className="text-xs flex-shrink-0" style={{ color: 'var(--text-secondary)' }}>
            current
          </span>
        )}
      </span>
      <span className="block text-xs mt-0.5" style={{ color: 'var(--text-muted)' }}>
        {games}{analyzed} · {lastImport}
      </span>
    </Link>
  )
}
