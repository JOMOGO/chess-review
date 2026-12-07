import { useState, useRef, useEffect, useMemo, useId, type ReactNode } from 'react'
import { useParams, useSearchParams } from 'react-router-dom'
import BackButton from '../components/BackButton'
import GameRow, { GameRowSkeleton } from '../components/GameRow'
import SourceLink from '../components/SourceLink'
import { LoadingRegion, Skeleton, SkeletonText } from '../components/Skeleton'
import { useQuery, keepPreviousData } from '@tanstack/react-query'
import {
  listGames, TERMINATIONS, type GameListParams, type Provider, type Termination, type TimeRange,
} from '../api/client'
import { isProvider, providerName, PROVIDERS } from '../lib/provider'
import { usePlayerProviders } from '../lib/usePlayerData'
import QueryError from '../components/QueryError'
import MotifName from '../components/MotifName'
import { motifInSentence } from '../lib/motifs'
import { rangeToPlayedFrom } from '../lib/timeRange'
import { terminationLabel } from '../lib/format'
import { usePageWidth } from '../lib/pageWidth'

const TIME_CLASSES = [
  { value: 'bullet', label: 'Bullet', icon: '⚡' },
  { value: 'blitz', label: 'Blitz', icon: '🔥' },
  { value: 'rapid', label: 'Rapid', icon: '⏱' },
  // Only Lichess games are classical; chess.com has no such time class.
  { value: 'classical', label: 'Classical', icon: '⌛' },
  { value: 'daily', label: 'Daily', icon: '📅' },
]

const COLORS = [
  { value: 'white', label: 'White', icon: '♔' },
  { value: 'black', label: 'Black', icon: '♚' },
]

const RESULTS = [
  { value: 'win', label: 'Win', icon: '✓', color: 'text-green-400' },
  { value: 'loss', label: 'Loss', icon: '✕', color: 'text-red-400' },
  { value: 'draw', label: 'Draw', icon: '½', color: 'text-gray-400' },
]

const PAGE_SIZE = 25
// Two columns of games from 1920 px (read row by row).
const GAME_LIST_GRID = 'grid grid-cols-1 gap-1.5 3xl:grid-cols-2'
// Placeholder rows while the first page of games loads.
const LIST_PLACEHOLDERS = 10

type Sort = NonNullable<GameListParams['sort']>
type Order = NonNullable<GameListParams['order']>

function dateToIso(d: string): string | undefined {
  if (!d) return undefined
  return new Date(d + 'T00:00:00').toISOString()
}

function endOfDayIso(d: string): string | undefined {
  if (!d) return undefined
  return new Date(d + 'T23:59:59.999').toISOString()
}

function parseNum(v: string): number | undefined {
  const n = parseInt(v, 10)
  return Number.isFinite(n) ? n : undefined
}

const RANGE_LABELS: Record<Exclude<TimeRange, 'all'>, string> = {
  day: 'last 24 hours',
  week: 'last 7 days',
  month: 'last 30 days',
  year: 'last 365 days',
}

function parseRange(v: string | null): Exclude<TimeRange, 'all'> | '' {
  return v && v in RANGE_LABELS ? (v as Exclude<TimeRange, 'all'>) : ''
}

// Any other value would be a 422 from the backend: ignore it.
function parseTermination(v: string | null): Termination | '' {
  return v && (TERMINATIONS as string[]).includes(v) ? (v as Termination) : ''
}

export default function GameList() {
  const { id } = useParams<{ id: string }>()
  const [searchParams, setSearchParams] = useSearchParams()
  usePageWidth('wide')

  // Filter state — stored in URL so refresh / share works.
  const [page, setPage] = useState<number>(() => parseInt(searchParams.get('page') || '1', 10) || 1)
  const [timeClasses, setTimeClasses] = useState<string[]>(() =>
    searchParams.get('time') ? searchParams.get('time')!.split(',') : [],
  )
  const [colors, setColors] = useState<string[]>(() =>
    searchParams.get('color') ? searchParams.get('color')!.split(',') : [],
  )
  const [results, setResults] = useState<string[]>(() =>
    searchParams.get('result') ? searchParams.get('result')!.split(',') : [],
  )
  const [opening, setOpening] = useState<string>(searchParams.get('opening') || '')
  // Group filters set by links from the analysis pages (a recommendation,
  // an opening, a node of the move tree). Shown as removable chips.
  const [openingName, setOpeningName] = useState<string>(searchParams.get('openingName') || '')
  const [eco, setEco] = useState<string>(searchParams.get('eco') || '')
  const [endgame, setEndgame] = useState<string>(searchParams.get('endgame') || '')
  const [motif, setMotif] = useState<string>(searchParams.get('motif') || '')
  const [position, setPosition] = useState<string>(searchParams.get('position') || '')
  // How the game ended (?termination=, also set by links from Game Endings
  // and the losing-on-time recommendation).
  const [termination, setTermination] = useState<Termination | ''>(() =>
    parseTermination(searchParams.get('termination')),
  )
  // Same tokens as the app-wide range (last N days up to now).
  const [range, setRange] = useState<Exclude<TimeRange, 'all'> | ''>(() =>
    parseRange(searchParams.get('range')),
  )
  const [oppMin, setOppMin] = useState<string>(searchParams.get('oppMin') || '')
  const [oppMax, setOppMax] = useState<string>(searchParams.get('oppMax') || '')
  const [meMin, setMeMin] = useState<string>(searchParams.get('meMin') || '')
  const [meMax, setMeMax] = useState<string>(searchParams.get('meMax') || '')
  const [from, setFrom] = useState<string>(searchParams.get('from') || '')
  const [to, setTo] = useState<string>(searchParams.get('to') || '')
  const [analyzed, setAnalyzed] = useState<'all' | 'yes' | 'no'>(
    (searchParams.get('analyzed') as 'all' | 'yes' | 'no') || 'all',
  )
  // Only your bookmarked games (?bookmarked=yes, also the dashboard's "View all").
  const [bookmarked, setBookmarked] = useState<boolean>(searchParams.get('bookmarked') === 'yes')
  // The site the games come from (?provider=, also set by the rating-wall
  // recommendation, whose rating bounds are one site's scale).
  const [provider, setProvider] = useState<Provider | ''>(() => {
    const v = searchParams.get('provider')
    return isProvider(v) ? v : ''
  })
  const sources = usePlayerProviders(id)
  const [sort, setSort] = useState<Sort>((searchParams.get('sort') as Sort) || 'played_at')
  const [order, setOrder] = useState<Order>((searchParams.get('order') as Order) || 'desc')

  // Backend supports a single value per filter; for multi-select we fall back
  // to client-side filtering of the current page when more than one is picked.
  // For single-select we just push the value through.
  const apiTimeClass = timeClasses.length === 1 ? timeClasses[0] : undefined
  const apiColor = colors.length === 1 ? colors[0] : undefined
  const apiResult = results.length === 1 ? results[0] : undefined

  const offset = (page - 1) * PAGE_SIZE

  // Persist URL state whenever filters or page change.
  useEffect(() => {
    const next = new URLSearchParams()
    if (page > 1) next.set('page', String(page))
    if (timeClasses.length) next.set('time', timeClasses.join(','))
    if (colors.length) next.set('color', colors.join(','))
    if (results.length) next.set('result', results.join(','))
    if (opening) next.set('opening', opening)
    if (openingName) next.set('openingName', openingName)
    if (eco) next.set('eco', eco)
    if (endgame) next.set('endgame', endgame)
    if (motif) next.set('motif', motif)
    if (position) next.set('position', position)
    if (termination) next.set('termination', termination)
    if (range) next.set('range', range)
    if (oppMin) next.set('oppMin', oppMin)
    if (oppMax) next.set('oppMax', oppMax)
    if (meMin) next.set('meMin', meMin)
    if (meMax) next.set('meMax', meMax)
    if (from) next.set('from', from)
    if (to) next.set('to', to)
    if (analyzed !== 'all') next.set('analyzed', analyzed)
    if (bookmarked) next.set('bookmarked', 'yes')
    if (provider) next.set('provider', provider)
    if (sort !== 'played_at') next.set('sort', sort)
    if (order !== 'desc') next.set('order', order)
    setSearchParams(next, { replace: true })
  }, [
    page, timeClasses, colors, results, opening, openingName, eco, endgame, motif,
    position, termination, range, oppMin, oppMax, meMin, meMax, from, to, analyzed, bookmarked,
    provider, sort, order, setSearchParams,
  ])

  const apiParams: GameListParams = useMemo(() => ({
    limit: PAGE_SIZE,
    offset,
    time_class: apiTimeClass,
    user_color: apiColor,
    user_result: apiResult,
    opening_search: opening || undefined,
    opening_name: openingName || undefined,
    eco: eco || undefined,
    endgame: endgame || undefined,
    motif: motif || undefined,
    position: position || undefined,
    termination: termination || undefined,
    opp_rating_min: parseNum(oppMin),
    opp_rating_max: parseNum(oppMax),
    user_rating_min: parseNum(meMin),
    user_rating_max: parseNum(meMax),
    // An explicit start date wins over the range token.
    played_from: from ? dateToIso(from) : range ? rangeToPlayedFrom(range) : undefined,
    played_to: endOfDayIso(to),
    analyzed: analyzed === 'yes' ? true : analyzed === 'no' ? false : undefined,
    bookmarked: bookmarked || undefined,
    provider: provider || undefined,
    sort,
    order,
  }), [
    offset, apiTimeClass, apiColor, apiResult, opening, openingName, eco, endgame,
    motif, position, termination, range, oppMin, oppMax, meMin, meMax, from, to, analyzed,
    bookmarked, provider, sort, order,
  ])

  const query = useQuery({
    queryKey: ['games', id, apiParams],
    queryFn: () => listGames(id!, apiParams),
    enabled: !!id,
    placeholderData: keepPreviousData,
  })

  const total = query.data?.total ?? 0
  const rawGames = query.data?.games ?? []
  // Apply client-side filtering only when the user has multiple values picked
  // for a filter the API can't natively handle.
  const games = rawGames.filter((g) => {
    if (timeClasses.length > 1 && !timeClasses.includes(g.time_class)) return false
    if (colors.length > 1 && !colors.includes(g.user_color)) return false
    if (results.length > 1 && !results.includes(g.user_result)) return false
    return true
  })

  const hasMultiFilters =
    timeClasses.length > 1 || colors.length > 1 || results.length > 1
  const hasAnyFilter =
    timeClasses.length > 0 || colors.length > 0 || results.length > 0
    || !!opening || !!openingName || !!eco || !!endgame || !!motif || !!position || !!termination || !!range
    || !!oppMin || !!oppMax || !!meMin || !!meMax || !!from || !!to
    || analyzed !== 'all' || bookmarked || !!provider
  // The site filter only for a player with accounts at both sites. For a
  // player with one account a ?provider= from a link is that account's site,
  // so it changes nothing and stays out of sight (Clear all resets it).
  const showSiteFilter = (sources?.length ?? 0) > 1
  // When multi-select is active we can't trust server total — show a hint.

  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE))

  const resetPage = () => setPage(1)
  const clearAll = () => {
    setTimeClasses([]); setColors([]); setResults([])
    setOpening(''); setOppMin(''); setOppMax('')
    setOpeningName(''); setEco(''); setEndgame(''); setMotif(''); setPosition(''); setTermination(''); setRange('')
    setMeMin(''); setMeMax(''); setFrom(''); setTo('')
    setAnalyzed('all'); setBookmarked(false); setProvider(''); setSort('played_at'); setOrder('desc')
    setPage(1)
  }

  return (
    <div>
      <BackButton to={'/players/' + id} label="Dashboard" />
      <h1
        className="text-2xl font-bold mb-4 flex items-center gap-2"
        style={{ color: 'var(--text-primary)' }}
      >
        <span>♟</span> Games
      </h1>

      {/* Quick filters. Below 640 px a column of small grids (the three
          menus side by side, then the selects, sort and buttons in pairs);
          from 640 px the groups dissolve (`contents`) into one wrapping row. */}
      <div className="flex flex-col gap-2 mb-3 sm:flex-row sm:flex-wrap sm:items-center">
        <div className="grid grid-cols-3 gap-2 sm:contents">
          <MultiSelect
            label="Time"
            options={TIME_CLASSES}
            selected={timeClasses}
            onChange={(v) => { setTimeClasses(v); resetPage() }}
          />
          <MultiSelect
            label="Color"
            options={COLORS}
            selected={colors}
            onChange={(v) => { setColors(v); resetPage() }}
          />
          <MultiSelect
            label="Result"
            options={RESULTS}
            selected={results}
            onChange={(v) => { setResults(v); resetPage() }}
            alignEnd
          />
        </div>
        <div className="grid grid-cols-2 gap-2 sm:contents">
          <Select
            label="Analyzed"
            value={analyzed}
            onChange={(v) => { setAnalyzed(v as 'all' | 'yes' | 'no'); resetPage() }}
            options={[
              { value: 'all', label: 'All' },
              { value: 'yes', label: 'Analyzed' },
              { value: 'no', label: 'Not yet' },
            ]}
          />
          <Select
            label="How it ended"
            value={termination}
            onChange={(v) => { setTermination(parseTermination(v)); resetPage() }}
            options={[
              { value: '', label: 'Any' },
              ...TERMINATIONS.map((t) => ({ value: t, label: terminationLabel(t) })),
            ]}
          />
          {showSiteFilter && (
            <Select
              label="Site"
              value={provider}
              onChange={(v) => { setProvider(isProvider(v) ? v : ''); resetPage() }}
              options={[
                { value: '', label: 'Both' },
                ...PROVIDERS.map((p) => ({ value: p, label: providerName(p) })),
              ]}
            />
          )}
        </div>
        {/* Below 640 px two pairs, in page order: Bookmarked and the sort
            field, then the sort order and Clear all. */}
        <div className="grid grid-cols-2 gap-2 sm:contents">
          <button
            type="button"
            onClick={() => { setBookmarked(!bookmarked); resetPage() }}
            aria-pressed={bookmarked}
            title="Show only the games you bookmarked (the star on the review page)"
            className="px-3 py-1.5 text-xs rounded-lg border hover:border-indigo-500 focus-visible:outline-2 focus-visible:outline-[var(--focus-ring)]"
            style={{
              background: bookmarked ? 'var(--bg-hover)' : 'var(--bg-card)',
              borderColor: bookmarked ? 'var(--focus-ring)' : 'var(--border)',
              color: bookmarked ? 'var(--text-primary)' : 'var(--text-secondary)',
            }}
          >
            <span aria-hidden style={{ color: 'var(--warning)' }}>★</span> Bookmarked
          </button>
          <div className="flex items-center gap-2 min-w-0 sm:ml-2">
            <span className="text-xs shrink-0" style={{ color: 'var(--text-muted)' }} aria-hidden>Sort by</span>
            <Select
              ariaLabel="Sort by"
              value={sort}
              onChange={(v) => { setSort(v as Sort); resetPage() }}
              className="min-w-0 flex-1 sm:flex-none"
              options={[
                { value: 'played_at', label: 'Date' },
                { value: 'opp_rating', label: 'Opp rating' },
                { value: 'user_rating', label: 'Your rating' },
                { value: 'ply_count', label: 'Length' },
              ]}
            />
          </div>
          <Select
            ariaLabel="Sort order"
            value={order}
            onChange={(v) => { setOrder(v as Order); resetPage() }}
            options={[
              { value: 'desc', label: '↓ Descending' },
              { value: 'asc', label: '↑ Ascending' },
            ]}
          />
          <button
            onClick={clearAll}
            className="px-3 py-1.5 text-xs rounded-lg border hover:border-indigo-500"
            style={{
              background: 'var(--bg-card)',
              borderColor: 'var(--border)',
              color: 'var(--text-secondary)',
            }}
          >
            Clear all
          </button>
        </div>
      </div>

      {/* Group filters from links elsewhere in the app */}
      {(openingName || eco || endgame || motif || position || range) && (
        <div className="flex gap-2 mb-3 flex-wrap items-center text-xs">
          <span style={{ color: 'var(--text-muted)' }}>Showing only:</span>
          {openingName && (
            <FilterChip label={`Opening: ${openingName}`} onClear={() => { setOpeningName(''); resetPage() }} />
          )}
          {eco && <FilterChip label={`ECO ${eco}`} onClear={() => { setEco(''); resetPage() }} />}
          {endgame && (
            <FilterChip label={`Won endgame reached: ${endgame}`} onClear={() => { setEndgame(''); resetPage() }} />
          )}
          {motif && (
            <FilterChip
              label={`Missed tactic: ${motifInSentence(motif)}`}
              onClear={() => { setMotif(''); resetPage() }}
            >
              Missed tactic: <MotifName motif={motif}>{motifInSentence(motif)}</MotifName>
            </FilterChip>
          )}
          {position && (
            <FilterChip
              label="Through a position from the move tree"
              title={position}
              onClear={() => { setPosition(''); resetPage() }}
            />
          )}
          {range && (
            <FilterChip label={`Played in the ${RANGE_LABELS[range]}`} onClear={() => { setRange(''); resetPage() }} />
          )}
        </div>
      )}

      {/* Advanced filters (Elo + dates + opening) */}
      <div
        className="rounded-lg border p-3 mb-4 grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 2xl:grid-cols-4 gap-3"
        style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
      >
        <RangeRow
          label="Opponent Elo"
          min={oppMin} max={oppMax}
          onMin={(v) => { setOppMin(v); resetPage() }}
          onMax={(v) => { setOppMax(v); resetPage() }}
          minPlaceholder="any" maxPlaceholder="any"
        />
        <RangeRow
          label="Your Elo"
          min={meMin} max={meMax}
          onMin={(v) => { setMeMin(v); resetPage() }}
          onMax={(v) => { setMeMax(v); resetPage() }}
          minPlaceholder="any" maxPlaceholder="any"
        />
        <DateRangeRow
          label="Date range"
          from={from} to={to}
          onFrom={(v) => { setFrom(v); resetPage() }}
          onTo={(v) => { setTo(v); resetPage() }}
        />
        <div className="sm:col-span-2 lg:col-span-3 2xl:col-span-1">
          <label
            htmlFor="game-list-opening"
            className="text-xs uppercase tracking-wide block mb-1"
            style={{ color: 'var(--text-muted)' }}
          >
            Opening contains
          </label>
          <input
            id="game-list-opening"
            value={opening}
            onChange={(e) => { setOpening(e.target.value); resetPage() }}
            placeholder="e.g. Caro-Kann, Sicilian, Catalan…"
            className="w-full px-3 py-1.5 text-sm rounded-md border"
            style={{
              background: 'var(--bg-primary)',
              borderColor: 'var(--border)',
              color: 'var(--text-primary)',
            }}
          />
        </div>
      </div>

      {query.isLoading && !query.isPlaceholderData && (
        <LoadingRegion label="Loading...">
          <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-2 mb-3 text-sm">
            <SkeletonText className="w-56" />
            <Skeleton className="h-[26px] w-44" />
          </div>
          <div className={GAME_LIST_GRID}>
            {Array.from({ length: LIST_PLACEHOLDERS }, (_, i) => (
              <GameRowSkeleton key={i} large external metaLines={2} />
            ))}
          </div>
        </LoadingRegion>
      )}

      {query.isError && (
        <QueryError
          message="Could not load your games."
          error={query.error}
          onRetry={() => query.refetch()}
        />
      )}

      {query.data && !query.isError && (
        <>
          <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-2 mb-3 text-sm">
            <span className="min-w-0" style={{ color: 'var(--text-secondary)' }}>
              {total.toLocaleString()} game{total !== 1 ? 's' : ''} match.{' '}
              {total > 0 && (
                <>
                  Showing{' '}
                  <span style={{ color: 'var(--text-primary)' }}>
                    {(offset + 1).toLocaleString()}–
                    {Math.min(offset + games.length, total).toLocaleString()}
                  </span>
                  .
                </>
              )}
              {hasMultiFilters && (
                <span className="ml-2" style={{ color: 'var(--text-muted)' }}>
                  (extra multi-filters applied on this page)
                </span>
              )}
            </span>
            <Pagination
              page={page}
              totalPages={totalPages}
              onChange={setPage}
              compact
            />
          </div>

          <div className={GAME_LIST_GRID}>
            {games.map((g) => {
              const oppRating = g.user_color === 'white' ? g.black_rating : g.white_rating
              const myRating = g.user_color === 'white' ? g.white_rating : g.black_rating
              return (
                <GameRow
                  key={g.id}
                  large
                  external={g.source_url
                    ? <SourceLink url={g.source_url} provider={g.provider} />
                    : undefined}
                  to={`/games/${g.id}`}
                  from={`/players/${id}/games?${searchParams.toString()}`}
                  userColor={g.user_color}
                  result={g.user_result}
                  playedAt={g.played_at}
                  players={
                    <>
                      {g.white_username}
                      {g.white_rating ? ` (${g.white_rating})` : ''} vs{' '}
                      {g.black_username}
                      {g.black_rating ? ` (${g.black_rating})` : ''}
                    </>
                  }
                  badge={
                    <>
                      {g.is_bookmarked && (
                        <span className="text-sm leading-none" style={{ color: 'var(--warning)' }}
                          role="img" aria-label="Bookmarked" title="Bookmarked">★</span>
                      )}
                      {g.has_notes && (
                        <span className="text-xs leading-none" style={{ color: 'var(--text-muted)' }}
                          role="img" aria-label="Has a note" title="Has a note">✎</span>
                      )}
                      {!g.analyzed_at && (
                        <span
                          className="text-[10px] px-1.5 py-0.5 rounded ml-1"
                          style={{
                            background: 'var(--bg-hover)',
                            color: 'var(--text-muted)',
                          }}
                        >
                          not analyzed
                        </span>
                      )}
                    </>
                  }
                  meta={
                    // Wraps inside the card (a container): below 36rem of
                    // card width the opening has a line of its own; the other
                    // items each keep their "|" in front and wrap as a whole.
                    <span className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
                      <span className="basis-full min-w-0 @xl:basis-auto">{g.opening_name || g.eco || '?'}</span>
                      <span className="whitespace-nowrap">
                        <span className="hidden @xl:inline mr-2" style={{ color: 'var(--text-muted)' }}>|</span>
                        {TIME_CLASSES.find((t) => t.value === g.time_class)?.icon} {g.time_class} {g.time_control}
                      </span>
                      {g.termination && g.termination !== 'unknown' && (
                        <span className="whitespace-nowrap">
                          <span className="mr-2" style={{ color: 'var(--text-muted)' }}>|</span>
                          {terminationLabel(g.termination)}
                        </span>
                      )}
                      {(myRating || oppRating) && (
                        <span className="whitespace-nowrap">
                          <span className="mr-2" style={{ color: 'var(--text-muted)' }}>|</span>
                          you {myRating ?? '?'} vs {oppRating ?? '?'}
                        </span>
                      )}
                    </span>
                  }
                />
              )
            })}
          </div>

          {games.length === 0 && (
            <p style={{ color: 'var(--text-muted)' }}>
              {total === 0 && !hasAnyFilter
                ? 'No games imported yet. Your games appear here once an import has downloaded them.'
                : 'No games match the current filters.'}
            </p>
          )}

          {totalPages > 1 && (
            <div className="flex justify-center mt-5">
              <Pagination page={page} totalPages={totalPages} onChange={setPage} />
            </div>
          )}
        </>
      )}
    </div>
  )
}

// `children`, when given, is shown instead of `label` (a motif name with its
// explanation); `label` stays the plain text for the remove button's name.
function FilterChip({ label, title, onClear, children }: {
  label: string
  title?: string
  onClear: () => void
  children?: ReactNode
}) {
  return (
    <span
      className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border bg-indigo-600/20 border-indigo-500 text-indigo-300"
      title={title}
    >
      <span>{children ?? label}</span>
      <button onClick={onClear} className="ml-0.5 hover:text-white" title="Remove this filter" aria-label={`Remove filter: ${label}`}>
        ✕
      </button>
    </span>
  )
}

function MultiSelect({
  label,
  options,
  selected,
  onChange,
  alignEnd = false,
}: {
  label: string
  options: { value: string; label: string; icon: string; color?: string }[]
  selected: string[]
  onChange: (values: string[]) => void
  /** Below 640 px the list opens to the left from the button's right edge
   * (for the menu at the right of the row, so it stays inside the window). */
  alignEnd?: boolean
}) {
  const [open, setOpen] = useState(false)
  const ref = useRef<HTMLDivElement>(null)
  const buttonRef = useRef<HTMLButtonElement>(null)
  const menuId = useId()

  useEffect(() => {
    const handler = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false)
    }
    document.addEventListener('mousedown', handler)
    return () => document.removeEventListener('mousedown', handler)
  }, [])

  // Escape closes the list and puts the focus back on its button.
  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return
      e.stopPropagation()
      setOpen(false)
      buttonRef.current?.focus()
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [open])

  const toggle = (value: string) => {
    onChange(
      selected.includes(value)
        ? selected.filter((v) => v !== value)
        : [...selected, value]
    )
  }

  return (
    <div ref={ref} className="relative">
      <button
        ref={buttonRef}
        type="button"
        onClick={() => setOpen(!open)}
        aria-haspopup="true"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        className={`w-full sm:w-auto justify-center px-3 py-1.5 text-sm rounded-lg border flex items-center gap-1.5
          ${selected.length > 0
            ? 'bg-indigo-600/20 border-indigo-500 text-indigo-300'
            : ''
          } hover:border-indigo-400`}
        style={
          selected.length === 0
            ? { background: 'var(--bg-card)', borderColor: 'var(--border)', color: 'var(--text-secondary)' }
            : undefined
        }
      >
        {label}
        {selected.length > 0 && (
          <span className="bg-indigo-500 text-white text-xs rounded-full w-4 h-4 flex items-center justify-center">
            {selected.length}
            <span className="sr-only"> selected</span>
          </span>
        )}
        <span className="text-xs ml-0.5" aria-hidden>▾</span>
      </button>

      {open && (
        <div
          id={menuId}
          role="group"
          aria-label={label}
          className={`absolute top-full ${alignEnd ? 'right-0 sm:right-auto sm:left-0' : 'left-0'} mt-1 rounded-lg shadow-xl z-50 min-w-[140px] max-w-[calc(100vw-2*var(--page-gutter))] border`}
          style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
        >
          {options.map((opt) => (
            <button
              key={opt.value}
              type="button"
              role="checkbox"
              aria-checked={selected.includes(opt.value)}
              onClick={() => toggle(opt.value)}
              className="w-full px-3 py-2 text-sm text-left flex items-center gap-2 hover:bg-raised"
              style={{
                color: selected.includes(opt.value)
                  ? 'var(--text-primary)'
                  : 'var(--text-secondary)',
              }}
            >
              <span
                aria-hidden
                className="w-3.5 h-3.5 border rounded flex items-center justify-center text-[10px]"
                style={
                  selected.includes(opt.value)
                    ? { background: '#6366f1', borderColor: '#6366f1', color: 'white' }
                    : { borderColor: 'var(--border)' }
                }
              >
                {selected.includes(opt.value) ? '✓' : ''}
              </span>
              <span aria-hidden>{opt.icon}</span>
              <span className={opt.color}>{opt.label}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  )
}

function Select({
  label,
  ariaLabel,
  value,
  onChange,
  options,
  className = '',
}: {
  label?: string
  /** Name for screen readers when there is no visible label. */
  ariaLabel?: string
  value: string
  onChange: (v: string) => void
  options: { value: string; label: string }[]
  /** Extra classes for the outer label (placement in a grid or row). */
  className?: string
}) {
  // Below 640 px the field fills its cell (the select takes the room the
  // label leaves); from 640 px it is as wide as its longest option.
  return (
    <label
      className={`flex sm:inline-flex items-center gap-1 text-xs min-w-0 ${className}`}
      style={{ color: 'var(--text-secondary)' }}
    >
      {label && <span className="shrink-0">{label}</span>}
      <select
        aria-label={label ? undefined : ariaLabel}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className="min-w-0 flex-1 sm:flex-none px-2 py-1 text-sm rounded-md border"
        style={{
          background: 'var(--bg-card)',
          borderColor: 'var(--border)',
          color: 'var(--text-primary)',
        }}
      >
        {options.map((o) => (
          <option key={o.value} value={o.value}>{o.label}</option>
        ))}
      </select>
    </label>
  )
}

function RangeRow({
  label,
  min,
  max,
  onMin,
  onMax,
  minPlaceholder,
  maxPlaceholder,
}: {
  label: string
  min: string
  max: string
  onMin: (v: string) => void
  onMax: (v: string) => void
  minPlaceholder: string
  maxPlaceholder: string
}) {
  const id = useId()
  return (
    <div role="group" aria-labelledby={id}>
      <span id={id} className="text-xs uppercase tracking-wide block mb-1" style={{ color: 'var(--text-muted)' }}>
        {label}
      </span>
      <div className="flex gap-2 items-center">
        <input
          type="number"
          inputMode="numeric"
          aria-label={`${label}: minimum`}
          value={min}
          onChange={(e) => onMin(e.target.value)}
          placeholder={minPlaceholder}
          className="w-full px-2 py-1 text-sm rounded-md border"
          style={{ background: 'var(--bg-primary)', borderColor: 'var(--border)', color: 'var(--text-primary)' }}
        />
        <span style={{ color: 'var(--text-muted)' }}>—</span>
        <input
          type="number"
          inputMode="numeric"
          aria-label={`${label}: maximum`}
          value={max}
          onChange={(e) => onMax(e.target.value)}
          placeholder={maxPlaceholder}
          className="w-full px-2 py-1 text-sm rounded-md border"
          style={{ background: 'var(--bg-primary)', borderColor: 'var(--border)', color: 'var(--text-primary)' }}
        />
      </div>
    </div>
  )
}

function DateRangeRow({
  label,
  from,
  to,
  onFrom,
  onTo,
}: {
  label: string
  from: string
  to: string
  onFrom: (v: string) => void
  onTo: (v: string) => void
}) {
  const id = useId()
  return (
    <div role="group" aria-labelledby={id}>
      <span id={id} className="text-xs uppercase tracking-wide block mb-1" style={{ color: 'var(--text-muted)' }}>
        {label}
      </span>
      <div className="flex gap-2 items-center">
        <input
          type="date"
          aria-label={`${label}: from`}
          value={from}
          onChange={(e) => onFrom(e.target.value)}
          className="w-full px-2 py-1 text-sm rounded-md border"
          style={{ background: 'var(--bg-primary)', borderColor: 'var(--border)', color: 'var(--text-primary)' }}
        />
        <span style={{ color: 'var(--text-muted)' }}>—</span>
        <input
          type="date"
          aria-label={`${label}: to`}
          value={to}
          onChange={(e) => onTo(e.target.value)}
          className="w-full px-2 py-1 text-sm rounded-md border"
          style={{ background: 'var(--bg-primary)', borderColor: 'var(--border)', color: 'var(--text-primary)' }}
        />
      </div>
    </div>
  )
}

function Pagination({
  page,
  totalPages,
  onChange,
  compact = false,
}: {
  page: number
  totalPages: number
  onChange: (p: number) => void
  compact?: boolean
}) {
  if (totalPages <= 1) return null

  const go = (p: number) => onChange(Math.max(1, Math.min(totalPages, p)))

  // Build a compact window of page numbers around the current page.
  const window: (number | '…')[] = []
  const add = (n: number) => {
    if (!window.includes(n)) window.push(n)
  }
  add(1)
  for (let i = page - 1; i <= page + 1; i++) {
    if (i > 1 && i < totalPages) add(i)
  }
  if (totalPages > 1) add(totalPages)

  // Insert ellipses where there is a gap.
  const withGaps: (number | '…')[] = []
  for (let i = 0; i < window.length; i++) {
    if (i > 0) {
      const prev = window[i - 1]
      const cur = window[i]
      if (typeof prev === 'number' && typeof cur === 'number' && cur - prev > 1) {
        withGaps.push('…')
      }
    }
    withGaps.push(window[i])
  }

  const btnClass = (active: boolean, disabled: boolean) =>
    `px-2.5 py-1 text-xs rounded-md border min-w-[28px] text-center ${
      active ? 'bg-indigo-600 text-white border-indigo-500' : ''
    } ${disabled ? 'opacity-40' : 'hover:border-indigo-500'}`

  const inactiveStyle = {
    background: 'var(--bg-card)',
    borderColor: 'var(--border)',
    color: 'var(--text-secondary)',
  }

  return (
    <nav aria-label="Pages" className={`flex items-center gap-1 ${compact ? '' : 'flex-wrap'}`}>
      <button
        type="button"
        aria-label="Previous page"
        onClick={() => go(page - 1)}
        disabled={page <= 1}
        className={btnClass(false, page <= 1)}
        style={inactiveStyle}
      >
        ‹
      </button>
      {withGaps.map((p, i) =>
        p === '…' ? (
          <span key={`gap-${i}`} className="px-1" style={{ color: 'var(--text-muted)' }}>…</span>
        ) : (
          <button
            key={p}
            type="button"
            aria-label={`Page ${p}`}
            aria-current={p === page ? 'page' : undefined}
            onClick={() => go(p)}
            className={btnClass(p === page, false)}
            style={p === page ? undefined : inactiveStyle}
          >
            {p}
          </button>
        ),
      )}
      <button
        type="button"
        aria-label="Next page"
        onClick={() => go(page + 1)}
        disabled={page >= totalPages}
        className={btnClass(false, page >= totalPages)}
        style={inactiveStyle}
      >
        ›
      </button>
    </nav>
  )
}
