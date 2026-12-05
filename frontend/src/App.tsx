import { Routes, Route, Link, Navigate, useLocation, useNavigate } from 'react-router-dom'
import { useEffect, useRef, useState } from 'react'
import PlayerImport from './pages/PlayerImport'
import PlayerDashboard from './pages/PlayerDashboard'
import GameList from './pages/GameList'
import GameReview from './pages/GameReview'
import Openings from './pages/Openings'
import OpeningsLegacyRedirect from './pages/OpeningsLegacyRedirect'
import PhaseDashboard from './pages/PhaseDashboard'
import TimePressure from './pages/TimePressure'
import AccuracyTrend from './pages/AccuracyTrend'
import RatingPerformance from './pages/RatingPerformance'
import Recommendations from './pages/Recommendations'
import TacticalPatterns from './pages/TacticalPatterns'
import EndgameConversion from './pages/EndgameConversion'
import GameEndings from './pages/GameEndings'
import Practice from './pages/Practice'
import Settings from './pages/Settings'
import NotFound from './pages/NotFound'
import ErrorBoundary from './components/ErrorBoundary'
import ImportToast from './components/ImportToast'
import StartupScreen from './components/StartupScreen'
import UpdateBanner from './components/UpdateBanner'
import { useQuery } from '@tanstack/react-query'
import { getHealth, isApiError, startImport } from './api/client'
import {
  getStoredPlayer, getStoredImport, setStoredImport, isToastVisible, setToastVisible, onImportChanged,
  clearStoredPlayer, isAutoImportDone, suppressAutoImport,
} from './lib/storage'
import { useStoredPlayer } from './lib/usePlayerData'
import { useTheme } from './lib/useTheme'
import { providerName } from './lib/provider'

// Module-level so React StrictMode's double mount can't send two requests.
let autoImportInFlight = false
// The backend handed back a job that was already running instead of
// starting the import; try again once that job has ended.
let autoImportAfterJob = false

// Pull any new games of the active player from its source (chess.com or
// Lichess) automatically when the app opens. The
// backend only fetches the months since the previous import and skips games
// already in the local DB, so this is cheap when nothing is new. If a job is
// already running for the player (e.g. the startup re-analysis), the backend
// returns that job (`started: false`) instead of starting a second one; we
// show it and start the real import as soon as it has finished, so a game
// that keeps failing analysis can't block new games forever. A leftover
// stored import from an earlier session must not block this either. The
// ImportToast reacts to setStoredImport() and shows progress on its own.
// Once per app launch (a sessionStorage flag, see lib/storage.ts); cancelling
// a job sets that flag too, so nothing starts again by itself afterwards.
// Waits until the backend has finished starting up (`ready`): before that
// every API call is answered with 503.
function useAutoImportOnOpen(ready: boolean) {
  // Held in a ref: useNavigate's identity changes on every navigation and
  // must not re-run the effect below.
  const navigate = useNavigate()
  const navigateRef = useRef(navigate)
  useEffect(() => { navigateRef.current = navigate }, [navigate])

  useEffect(() => {
    if (!ready) return
    const attempt = () => {
      if (autoImportInFlight || isAutoImportDone()) return
      const saved = getStoredPlayer()
      if (!saved) return            // nothing imported yet — first run uses the import page
      autoImportInFlight = true
      startImport(saved.id)
        .then(({ job_id, started }) => {
          if (started) suppressAutoImport()
          else autoImportAfterJob = true
          setStoredImport({ playerId: saved.id, jobId: job_id, auto: true })
        })
        .catch((e: unknown) => {
          // The stored player is gone from the database: forget it and show
          // the import page instead of a dead dashboard (the dashboard does
          // the same when it gets the 404 first).
          if (isApiError(e, 404)) {
            clearStoredPlayer()
            const path = window.location.pathname
            if (path === '/' || path.startsWith(`/players/${saved.id}`)) {
              navigateRef.current('/', {
                replace: true,
                state: { playerGone: true, username: saved.username, provider: saved.provider },
              })
            }
          }
          // Otherwise leave it — the Force import button is still available.
          suppressAutoImport()
        })
        .finally(() => { autoImportInFlight = false })
    }
    attempt()
    // The toast clears the stored import when a job ends.
    return onImportChanged(() => {
      if (autoImportAfterJob && !getStoredImport()) {
        autoImportAfterJob = false
        attempt()  // does nothing if the job was cancelled (flag set)
      }
    })
  }, [ready])
}

// Polls /api/health quickly until the backend reports `ready`, then stops
// (the ImportToast keeps its own slow health poll on the same query).
function useBackendReady() {
  const query = useQuery({
    queryKey: ['health'],
    queryFn: getHealth,
    refetchInterval: (q) => (q.state.data?.startup === 'ready' ? false : 1000),
    retry: false,
  })
  return {
    ready: query.data?.startup === 'ready',
    health: query.data,
    unreachable: query.isError,
  }
}

// `/` is the start page: the stored player's dashboard when there is one,
// else the import page. `/import` always shows the import page (Switch
// player), so choosing another player never bounces back.
function Home() {
  const saved = getStoredPlayer()
  return saved ? <Navigate to={`/players/${saved.id}`} replace /> : <PlayerImport />
}

function AppRoutes() {
  const location = useLocation()
  const saved = useStoredPlayer()

  return (
    // A crash while a page renders shows a message inside <main>; the
    // navigation bar stays usable, and moving to another page resets it.
    <ErrorBoundary
      resetKey={location.pathname}
      dashboardHref={saved ? `/players/${saved.id}` : '/'}
    >
    <Routes>
      <Route path="/" element={<Home />} />
      <Route path="/import" element={<PlayerImport />} />
      <Route path="/players/:id" element={<PlayerDashboard />} />
      <Route path="/players/:id/games" element={<GameList />} />
      <Route path="/games/:id" element={<GameReview />} />
      <Route path="/players/:id/openings" element={<Openings />} />
      <Route path="/players/:id/phases" element={<PhaseDashboard />} />
      <Route path="/players/:id/time" element={<TimePressure />} />
      <Route path="/players/:id/accuracy" element={<AccuracyTrend />} />
      {/* Legacy URL: redirect to umbrella with the list tab pre-selected. */}
      <Route path="/players/:id/opening-stats" element={<OpeningsLegacyRedirect />} />
      <Route path="/players/:id/ratings" element={<RatingPerformance />} />
      <Route path="/players/:id/recommendations" element={<Recommendations />} />
      <Route path="/players/:id/tactics" element={<TacticalPatterns />} />
      <Route path="/players/:id/endgames" element={<EndgameConversion />} />
      <Route path="/players/:id/endings" element={<GameEndings />} />
      <Route path="/players/:id/practice" element={<Practice />} />
      <Route path="/settings" element={<Settings />} />
      <Route path="*" element={<NotFound />} />
    </Routes>
    </ErrorBoundary>
  )
}

function App() {
  const { theme } = useTheme()
  const { ready, health, unreachable } = useBackendReady()
  useAutoImportOnOpen(ready)
  const bg = theme === 'dark' ? 'bg-[#1a1a2e]' : 'bg-gray-100'
  const navBg = theme === 'dark' ? 'bg-[#16162a] border-gray-700' : 'bg-white border-gray-200'

  return (
    <div className={`min-h-screen ${bg}`}>
      <nav className={`${navBg} border-b px-6 py-3 flex items-center justify-between`}>
        <Link to="/" className="text-xl font-bold hover:text-indigo-400"
          style={{ color: 'var(--text-primary)' }}>
          Chess Review
        </Link>
        <div className="flex items-center gap-3">
          <VersionBadge version={health?.version} />
          <PlayerNav />
          {ready && <SettingsLink />}
          {ready && <ToastToggle />}
          <ThemeToggle />
        </div>
      </nav>
      <main className="max-w-7xl mx-auto px-4 py-6">
        {ready ? <AppRoutes /> : <StartupScreen health={health} unreachable={unreachable} />}
      </main>
      {ready && <ImportToast />}
      {/* The update check answers during startup too (it needs neither the
          database nor the engine), so a build that can't finish starting
          can still be replaced by a newer one. */}
      <UpdateBanner />
    </div>
  )
}

// The running app version (from /api/health, which answers from the first
// second), left of the player name.
function VersionBadge({ version }: { version: string | undefined }) {
  if (!version) return null
  return (
    <span className="text-xs font-mono" style={{ color: 'var(--text-secondary)' }} title="App version">
      v{version}
    </span>
  )
}

function PlayerNav() {
  const saved = useStoredPlayer()
  const { pathname } = useLocation()
  if (!saved) return null
  const practicePath = `/players/${saved.id}/practice`
  const onPractice = pathname === practicePath
  return (
    <span className="flex items-center gap-3 text-sm">
      <Link to={`/players/${saved.id}`} style={{ color: 'var(--text-secondary)' }}
        className="hover:opacity-80 inline-flex items-baseline gap-1.5">
        {saved.username}
        <span className="text-xs" style={{ color: 'var(--text-muted)' }}>
          <span className="sr-only">on </span>{providerName(saved.provider)}
        </span>
      </Link>
      <Link
        to={practicePath}
        aria-current={onPractice ? 'page' : undefined}
        className="text-xs hover:text-indigo-400"
        style={{ color: onPractice ? 'var(--text-primary)' : 'var(--text-muted)' }}
        title="Practise the positions where you went wrong"
      >
        Practice
      </Link>
      {pathname !== '/import' && (
        <Link to="/import" style={{ color: 'var(--text-muted)' }}
          className="text-xs hover:text-indigo-400"
          title="Import or open another player">
          Switch player
        </Link>
      )}
    </span>
  )
}

function SettingsLink() {
  const { pathname } = useLocation()
  return (
    <Link
      to="/settings"
      aria-current={pathname === '/settings' ? 'page' : undefined}
      className="text-xs hover:text-indigo-400"
      style={{ color: pathname === '/settings' ? 'var(--text-primary)' : 'var(--text-muted)' }}
    >
      Settings
    </Link>
  )
}

function ThemeToggle() {
  const { theme, toggle } = useTheme()
  const label = theme === 'dark' ? 'Switch to light mode' : 'Switch to dark mode'
  return (
    <button
      type="button"
      onClick={toggle}
      aria-label={label}
      className="w-8 h-8 rounded-lg flex items-center justify-center border transition-colors"
      style={{
        borderColor: 'var(--border)',
        color: 'var(--text-secondary)',
        background: 'var(--bg-card)',
      }}
      title={label}
    >
      <span aria-hidden>{theme === 'dark' ? '☀' : '☽'}</span>
    </button>
  )
}

function ToastToggle() {
  const [hasImport, setHasImport] = useState(!!getStoredImport())
  const [visible, setVis] = useState(isToastVisible())

  useEffect(() => onImportChanged(() => {
    setHasImport(!!getStoredImport())
    setVis(isToastVisible())
  }), [])

  if (!hasImport) return null
  if (visible) return null  // toast is already showing, no need for icon

  return (
    <button
      type="button"
      onClick={() => setToastVisible(true)}
      aria-label="Show analysis progress"
      className="w-8 h-8 rounded-lg flex items-center justify-center border transition-colors relative"
      style={{ borderColor: 'var(--border)', color: 'var(--text-secondary)', background: 'var(--bg-card)' }}
      title="Show analysis progress"
    >
      <span aria-hidden>♛</span>
      <span aria-hidden className="absolute -top-1 -right-1 w-2.5 h-2.5 bg-indigo-500 rounded-full animate-pulse" />
    </button>
  )
}

export default App
