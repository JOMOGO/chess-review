import { Routes, Route, Link, Navigate, useLocation, useNavigate } from 'react-router-dom'
import { useEffect, useId, useMemo, useRef, useState } from 'react'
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
import { usePlayerProviders, useStoredPlayer } from './lib/usePlayerData'
import type { StoredPlayer } from './lib/storage'
import { useTheme } from './lib/useTheme'
import { playerProviders, providersName } from './lib/provider'
import { PageWidthContext, pageFrameClass } from './lib/pageWidth'
import type { PageWidth } from './lib/pageWidth'
import { Activity, ChevronDown, Menu as MenuIcon, Moon, Sun } from 'lucide-react'
import { PLACE_ICON } from './lib/icons'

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
          // Otherwise leave it — Check for new games and Force import on the
          // Settings page are still available.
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
  // How wide the current page may be (lib/pageWidth.ts); a page sets it
  // with usePageWidth. The navigation bar always takes the wide frame, so
  // it stays in place when the user moves between a normal and a wide page.
  const [pageWidth, setPageWidth] = useState<PageWidth>('normal')
  const widthState = useMemo(() => ({ width: pageWidth, setWidth: setPageWidth }), [pageWidth])
  const frame = pageFrameClass(pageWidth)
  const navFrame = pageFrameClass('wide')
  const bg = theme === 'dark' ? 'bg-page' : 'bg-gray-100'
  const navBg = theme === 'dark' ? 'bg-card border-gray-700' : 'bg-white border-gray-200'

  return (
    <PageWidthContext.Provider value={widthState}>
    <div className={`min-h-screen ${bg}`}>
      <nav className={`${navBg} border-b relative`} aria-label="Main">
        <div className={`${navFrame} py-3 flex items-center justify-between gap-3`}>
          <Link to="/" className="text-xl font-bold hover:text-indigo-400 shrink-0 whitespace-nowrap"
            style={{ color: 'var(--text-primary)' }}>
            Chess Review
          </Link>
          <div className="flex items-center gap-3 min-w-0">
            {/* From md (768 px) on everything fits in the bar; below that the
                version, the player and Settings move into the menu. */}
            <div className="hidden md:flex items-center gap-3 min-w-0">
              <VersionBadge version={health?.version} />
              <PlayerNav ready={ready} />
              {ready && <SettingsLink />}
            </div>
            {ready && <ToastToggle />}
            <ThemeToggle />
            <NavMenu version={health?.version} ready={ready} />
          </div>
        </div>
      </nav>
      <main className={`${frame} py-6`}>
        {/* Always this div, only its class changes: swapping the element
            would remount the page. */}
        <div className={pageWidth === 'read' ? 'page-read' : undefined}>
          {ready ? <AppRoutes /> : <StartupScreen health={health} unreachable={unreachable} />}
        </div>
      </main>
      {/* The progress card and the update notice: on a narrow window both sit
          at the bottom, stacked in this column so they never cover each
          other; from sm (640 px) on the column dissolves (display: contents)
          and each card takes its own place (top right, bottom right). */}
      <div className="fixed inset-x-0 bottom-0 z-50 px-[var(--page-gutter)] pb-3 flex flex-col gap-2
                      max-h-[75dvh] overflow-y-auto pointer-events-none *:pointer-events-auto sm:contents">
        {ready && <ImportToast />}
        {/* The update check answers during startup too (it needs neither the
            database nor the engine), so a build that can't finish starting
            can still be replaced by a newer one. */}
        <UpdateBanner />
      </div>
    </div>
    </PageWidthContext.Provider>
  )
}

// Below md: the version, the player, Switch player and Settings in a menu
// under a button. A disclosure (button + list of links), not an ARIA menu:
// Tab moves through the links, Escape closes it and returns to the button,
// a click outside or on a link closes it.
function NavMenu({ version, ready }: { version: string | undefined; ready: boolean }) {
  const [open, setOpen] = useState(false)
  const saved = useStoredPlayer()
  const sources = useNavSources(saved, ready)
  const { pathname } = useLocation()
  const buttonRef = useRef<HTMLButtonElement>(null)
  const panelRef = useRef<HTMLDivElement>(null)
  const panelId = useId()

  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setOpen(false)
        buttonRef.current?.focus()
      }
    }
    const onPointer = (e: Event) => {
      const t = e.target as Node | null
      if (t && (panelRef.current?.contains(t) || buttonRef.current?.contains(t))) return
      setOpen(false)
    }
    document.addEventListener('keydown', onKey)
    document.addEventListener('pointerdown', onPointer)
    return () => {
      document.removeEventListener('keydown', onKey)
      document.removeEventListener('pointerdown', onPointer)
    }
  }, [open])

  const item = 'flex items-center gap-2 px-3 py-2 rounded-md text-sm hover:bg-raised'
  const icon = 'size-4 shrink-0'
  return (
    <div className="md:hidden">
      <button
        ref={buttonRef}
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        aria-controls={panelId}
        className="h-8 px-2.5 rounded-lg flex items-center gap-1.5 border text-sm transition-colors"
        style={{ borderColor: 'var(--border)', color: 'var(--text-secondary)', background: 'var(--bg-card)' }}
      >
        <MenuIcon aria-hidden className="size-4 shrink-0" />
        Menu
        <ChevronDown aria-hidden className={`size-3.5 shrink-0 ${open ? 'rotate-180' : ''}`} />
      </button>
      <div
        ref={panelRef}
        id={panelId}
        hidden={!open}
        // A click on a link navigates; the menu closes with it.
        onClick={(e) => { if ((e.target as HTMLElement).closest('a')) setOpen(false) }}
        className="absolute top-full right-[var(--page-gutter)] mt-1 z-[60] w-64
                   max-w-[calc(100vw-2*var(--page-gutter))] rounded-lg border shadow-xl p-1.5
                   [overflow-wrap:anywhere]"
        style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
      >
        {saved && (
          <Link to={`/players/${saved.id}`} className={item} style={{ color: 'var(--text-primary)' }}>
            <PLACE_ICON.dashboard aria-hidden className={icon} />
            <span className="min-w-0">
              {saved.username}{' '}
              <span className="text-xs" style={{ color: 'var(--text-muted)' }}>
                <span className="sr-only">on </span>{sources}
              </span>
            </span>
          </Link>
        )}
        {saved && pathname !== '/import' && (
          <Link to="/import" className={item} style={{ color: 'var(--text-secondary)' }}
            title="Import or open another player">
            <PLACE_ICON.players aria-hidden className={icon} />
            Switch player
          </Link>
        )}
        {ready && (
          <Link to="/settings" className={item}
            aria-current={pathname === '/settings' ? 'page' : undefined}
            style={{ color: pathname === '/settings' ? 'var(--text-primary)' : 'var(--text-secondary)' }}>
            <PLACE_ICON.settings aria-hidden className={icon} />
            Settings
          </Link>
        )}
        {version && (
          <p className="px-3 pt-2 pb-1 mt-1 border-t text-xs font-mono"
            style={{ borderColor: 'var(--border)', color: 'var(--text-secondary)' }}>
            Version {version}
          </p>
        )}
      </div>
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

// "chess.com", or "chess.com and Lichess": from the player record once the
// backend is ready (so a link or removal elsewhere shows at once), from the
// stored player before that.
function useNavSources(saved: StoredPlayer | null, ready: boolean): string {
  const providers = usePlayerProviders(ready ? saved?.id : undefined)
  return providersName(providers ?? (saved ? playerProviders(saved) : []))
}

function PlayerNav({ ready }: { ready: boolean }) {
  const saved = useStoredPlayer()
  const sources = useNavSources(saved, ready)
  const { pathname } = useLocation()
  if (!saved) return null
  return (
    <span className="flex items-center gap-3 text-sm">
      <Link to={`/players/${saved.id}`} style={{ color: 'var(--text-secondary)' }}
        className="hover:opacity-80 inline-flex items-baseline gap-1.5">
        <PLACE_ICON.dashboard aria-hidden className="size-4 shrink-0 self-center" />
        {saved.username}
        <span className="text-xs" style={{ color: 'var(--text-muted)' }}>
          <span className="sr-only">on </span>{sources}
        </span>
      </Link>
      {pathname !== '/import' && (
        <Link to="/import" style={{ color: 'var(--text-muted)' }}
          className="text-xs hover:text-indigo-400 inline-flex items-center gap-1"
          title="Import or open another player">
          <PLACE_ICON.players aria-hidden className="size-3.5 shrink-0" />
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
      className="text-xs hover:text-indigo-400 inline-flex items-center gap-1"
      style={{ color: pathname === '/settings' ? 'var(--text-primary)' : 'var(--text-muted)' }}
    >
      <PLACE_ICON.settings aria-hidden className="size-3.5 shrink-0" />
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
      {theme === 'dark'
        ? <Sun aria-hidden className="size-4" />
        : <Moon aria-hidden className="size-4" />}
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
      <Activity aria-hidden className="size-4" />
      <span aria-hidden className="absolute -top-1 -right-1 w-2.5 h-2.5 bg-indigo-500 rounded-full animate-pulse" />
    </button>
  )
}

export default App
