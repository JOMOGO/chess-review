import {
  useEffect, useEffectEvent, useId, useLayoutEffect, useMemo, useRef, useState,
  type CSSProperties, type FormEvent, type KeyboardEvent as ReactKeyboardEvent, type ReactNode,
} from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Chessboard } from 'react-chessboard'
import type { PieceDropHandlerArgs, SquareHandlerArgs } from 'react-chessboard'
import { Chess } from 'chess.js'
import type { Move, Square } from 'chess.js'
import {
  checkPracticeMove, getPractice, getPracticeDaily, getPracticeProgress, recordPracticeAttempt,
  recordPracticeDailyOutcome, startPracticeDaily,
  type PracticeAttemptInput, type PracticeCheck, type PracticeDaily, type PracticeDailyItem,
  type PracticeDailyOutcome, type PracticeItem, type PracticeQueue, type PracticeStatus, type PracticeTally,
} from '../api/client'
import BackButton from '../components/BackButton'
import FilterGroup from '../components/FilterGroup'
import RangeTempoFilters from '../components/RangeTempoFilters'
import SegmentedControl from '../components/SegmentedControl'
import QueryError from '../components/QueryError'
import AnalysisEmpty from '../components/AnalysisEmpty'
import ClassificationBadge from '../components/ClassificationBadge'
import DisclosureArrow from '../components/DisclosureArrow'
import StreakBlock from '../components/StreakBlock'
import {
  BoardSkeleton, LoadingRegion, Skeleton, SkeletonCard, SkeletonText,
} from '../components/Skeleton'
import { useTimeRange } from '../lib/useTimeRange'
import { useTimeClass } from '../lib/useTimeClass'
import { beforeMove, gameHref, practiceHref, useFromHere } from '../lib/gameLinks'
import { MOTIFS, isMotif, motifLabel } from '../lib/motifs'
import MotifName, { MotifExplanation } from '../components/MotifName'
import { boardColor, motifColor, tint } from '../lib/palette'
import { formatDate, formatDueIn, formatUserEval, plural, timeClassLabel } from '../lib/format'
import { usePageWidth } from '../lib/pageWidth'
import { makeMove, parseTypedMove, uciMove } from '../lib/chessMoves'
import { useMotifHostTip } from '../lib/useMotifHostTip'
import { groupTitle, type PracticeGroup } from '../lib/practiceGroups'
import PracticeOverTime from './PracticeOverTime'

// Practice: your own errors as puzzles. The rules (which positions, the
// repetition schedule, when a move counts as right) are in the backend's
// analytics/practice.py; Today's 10 (the fixed daily set and the streak) in
// analytics/practice_daily.py.
//
// Two modes, in the URL (?mode=today|free; without it Today's 10, or free
// practice when a filter is given, as "Practice these" links do):
// - Today's 10: DailyPractice (the day's set from the backend) ->
//   DailySession (walks through it, then a summary) -> Puzzle.
// - Free practice: Practice (URL filters, the queue and progress queries) ->
//   PracticeSession (one fetched batch, walked through with an index; keyed
//   on the filters and a batch counter, so a background refetch of the queue
//   never swaps the puzzle you are solving) -> Puzzle.
// Puzzle is one position; keyed on the position, so its state starts fresh
// for every one.

const PHASES = ['opening', 'middlegame', 'endgame'] as const
type Phase = (typeof PHASES)[number]
const PHASE_LABEL: Record<string, string> = {
  opening: 'Opening',
  middlegame: 'Middlegame',
  endgame: 'Endgame',
}

type Mode = 'today' | 'free'

const BATCH_SIZE = 10

// Board tints, as in the game review.
const LAST_MOVE_TINT = 'rgba(234, 179, 8, 0.22)'
const SELECTED_TINT = 'rgba(129, 140, 248, 0.45)'
const TARGET_RING = 'inset 0 0 0 4px rgba(129, 140, 248, 0.55)'
const TARGET_DOT = 'radial-gradient(circle, rgba(129,140,248,0.55) 20%, transparent 22%)'
// Your own answer, and the move played in the game when it has the same
// squares as the best move (so it can't be a second arrow).
const ANSWER_RING = 'inset 0 0 0 4px var(--board-answer-ring)'
const PLAYED_RING = 'inset 0 0 0 4px var(--board-arrow-played)'

// cp_loss at or beyond this is a mate or tablebase score, not pawns.
const MATE_SCALE_CP = 5000

const FOCUS =
  'focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--focus-ring)]'
// The shared button styles of index.css: the page's main action, and the
// buttons beside and around it (same height, so a row lines up).
const BUTTON = 'btn-secondary'
const PRIMARY = 'btn-primary'
const CARD_STYLE = { background: 'var(--bg-card)', borderColor: 'var(--border)' }
// The width of the board's column in a puzzle: its grid column, at most 80%
// of the window height, rounded down to whole multiples of 8 px. A browser
// without CSS round() drops this and keeps `w-full max-w-[80vh]`.
const BOARD_COLUMN_STYLE: CSSProperties = { width: 'round(down, min(100%, 80vh), 8px)' }
// Room kept under the board when it is sized to the window (px): the
// line-nav buttons (mt-2 + 34), the key under the board (mt-2 + up to four
// lines) and a little space to the window's edge.
const UNDER_BOARD = 144
// The board never gets smaller than this from the window's height (px).
const MIN_BOARD_FIT = 256

// Board and panel of a puzzle:
// - below md stacked, the board on the column's width (at most 80vh);
// - from md side by side, an exception to "side by side from lg": stacked
//   at 768 the panel with the moves to make would sit below the fold. The
//   panel takes at least 18rem, the board the rest, at most what fits in
//   the window (--board-fit, useBoardFit);
// - lg and xl: the board column is 520 px (at most 80vh), as before 2.4;
// - from 2xl the board grows to what fits in the window (never smaller
//   than the 520 px of xl), leaving the panel at least 23rem.
const PUZZLE_GRID = 'grid grid-cols-1 md:grid-cols-[minmax(0,min(100%_-_19rem,var(--board-fit,80vh)))_minmax(0,1fr)] lg:grid-cols-[minmax(0,min(520px,80vh))_minmax(0,1fr)] 2xl:grid-cols-[minmax(0,min(max(520px,var(--board-fit,80vh)),100%_-_24rem))_minmax(0,1fr)] gap-4 items-start'
// The board's column (with the buttons and the key under it): the grid
// column, at most 80% of the window height, centred while stacked.
const BOARD_COLUMN = 'min-w-0 w-full max-w-[80vh] mx-auto md:mx-0'

/**
 * How big a puzzle's board may be so that it, with the buttons and the key
 * under it, fits in the window below where it starts on the page (used from
 * md to lg and from 2xl on; see PUZZLE_GRID). Measured from the page top, so
 * scrolling doesn't change it; again when the window or anything on the page
 * changes size (a filter row wrapping, a note above the puzzle). Returns the
 * ref for the grid and its style (--board-fit).
 */
function useBoardFit() {
  const gridRef = useRef<HTMLDivElement>(null)
  const [boardFit, setBoardFit] = useState<number | null>(null)
  useLayoutEffect(() => {
    const el = gridRef.current
    if (!el) return
    const recompute = () => {
      const top = el.getBoundingClientRect().top + window.scrollY
      const fit = Math.max(MIN_BOARD_FIT, Math.floor((window.innerHeight - top - UNDER_BOARD) / 8) * 8)
      setBoardFit((prev) => (prev === fit ? prev : fit))
    }
    recompute()
    const ro = new ResizeObserver(recompute)
    ro.observe(el)
    ro.observe(document.body)
    window.addEventListener('resize', recompute)
    return () => {
      ro.disconnect()
      window.removeEventListener('resize', recompute)
    }
  }, [])
  const style = boardFit != null ? { '--board-fit': `${boardFit}px` } as CSSProperties : undefined
  return { gridRef, style }
}

/** A puzzle while its positions load: the board's square at the size the
 * board will have (the same grid and measurement) and the panel beside it,
 * under the line that counts the positions. */
function PuzzleSkeleton() {
  const { gridRef, style } = useBoardFit()
  return (
    <LoadingRegion label="Loading...">
      <SkeletonText className="text-xs w-44 mb-2" />
      <div ref={gridRef} className={PUZZLE_GRID} style={style}>
        <div className={BOARD_COLUMN} style={BOARD_COLUMN_STYLE}>
          <BoardSkeleton className="w-full aspect-square" />
        </div>
        <SkeletonCard className="p-4 space-y-3">
          <div className="space-y-1">
            <SkeletonText className="font-semibold w-48" />
            <SkeletonText className="text-xs w-36" />
            <SkeletonText className="text-xs w-full max-w-xs" />
            <SkeletonText className="text-xs w-40" />
          </div>
          <SkeletonText className="text-sm w-48" />
          <SkeletonText className="text-lg font-semibold w-40" />
          <SkeletonText className="text-xs w-20" />
          <div>
            <SkeletonText className="text-xs w-full max-w-xs" />
            <SkeletonText className="text-xs w-24" />
          </div>
          <div className="flex gap-2">
            <Skeleton className="h-[34px] w-16 rounded-md" />
            <Skeleton className="h-[34px] w-28 rounded-md" />
          </div>
          <SkeletonText className="text-xs w-24" />
          <SkeletonText className="text-xs w-full max-w-xs" />
        </SkeletonCard>
      </div>
    </LoadingRegion>
  )
}

function isPhase(value: string | null): value is Phase {
  return !!value && (PHASES as readonly string[]).includes(value)
}

const shareText = (x: number | null) => (x == null ? '–' : `${Math.round(x * 100)}%`)

/** "12. Nf3" / "12... Nc6" for a move at `ply`. */
function moveText(ply: number, san: string): string {
  return `${Math.floor((ply + 1) / 2)}${ply % 2 === 1 ? '.' : '...'} ${san}`
}

/** Move numbers for a line whose first move is at `ply`: "12." before a
 * white move, "12..." before a first move by black, nothing otherwise. */
function linePrefix(ply: number, index: number): string {
  const p = ply + index
  const num = Math.ceil(p / 2)
  if (p % 2 === 1) return `${num}.`
  return index === 0 ? `${num}...` : ''
}

interface LineStep {
  san: string
  from: string
  to: string
  fen: string
}

/** The engine's main line played out from `fen` (the legal part of it). */
function buildLine(fen: string, sans: string[]): LineStep[] {
  const steps: LineStep[] = []
  try {
    const c = new Chess(fen)
    for (const san of sans) {
      const m = c.move(san)
      steps.push({ san: m.san, from: m.from, to: m.to, fen: m.after })
    }
  } catch {
    // keep the moves up to the first one that doesn't apply
  }
  return steps
}

interface Arrow {
  startSquare: string
  endSquare: string
  color: string
}

/** Length of an arrow in squares. */
function arrowLength(a: Arrow): number {
  const dx = a.endSquare.charCodeAt(0) - a.startSquare.charCodeAt(0)
  const dy = Number(a.endSquare[1]) - Number(a.startSquare[1])
  return Math.hypot(dx, dy)
}

const focusLabel = (f: { kind: string; key: string } | string | null): string | null => {
  if (!f) return null
  const [kind, key] = typeof f === 'string' ? f.split(':', 2) : [f.kind, f.key]
  if (kind === 'motif') return motifLabel(key)
  return `the ${(PHASE_LABEL[key] ?? key).toLowerCase()}`
}

// A motif as focus would give the puzzle away while it is being solved, so
// only a phase is named above the board.
const isPhaseFocus = (f: { kind: string; key: string } | string | null): boolean => {
  if (!f) return false
  return (typeof f === 'string' ? f.split(':', 1)[0] : f.kind) === 'phase'
}

// --- coming back, looking back --------------------------------------------------
//
// The state of every puzzle of a session (in progress or finished) is kept
// in memory, so a puzzle you leave (to look back at an earlier one, or to
// open its game) is as you left it when you come back: the tries, the hint,
// the result. The session itself (which position is current, which one is
// on screen) is remembered too, and its place is put in the URL (?puzzle=),
// which `from` carries to the game and back. Coming back with that
// parameter restores the session; a visit without it, or with one that
// doesn't match (other filters, another day, an app restart), starts as
// usual. Nothing is saved twice: a finished puzzle counts as recorded, and
// looking back at an earlier position only shows it.

const SHOWN_PARAM = 'puzzle'
const PROGRESS_PARAM = 'progress'

/** The group in ?progress= ("motif:fork", "phase:endgame"); unknown values are ignored. */
function parseGroup(value: string | null): PracticeGroup | null {
  if (!value) return null
  const [kind, key] = value.split(':', 2)
  if (kind === 'motif' && isMotif(key)) return { kind, key }
  if (kind === 'phase' && isPhase(key)) return { kind, key }
  return null
}

const groupRowId = (g: PracticeGroup) => `practice-group-${g.kind}-${g.key}`

/** What a puzzle looks like: in progress (`solving`) or finished. */
interface PuzzleState {
  status: 'solving' | 'solved' | 'revealed'
  tries: number
  hintUsed: boolean
  lastCheck: PracticeCheck | null
  feedback: { tone: Tone; text: string } | null
  record: { attempt: PracticeAttemptInput; error: unknown } | null
}

/** Puzzle states by `${playerId}|${memoKey}`; the memo key names the session. */
const puzzleStates = new Map<string, PuzzleState>()

const stateKey = (playerId: string, memoKey: string) => `${playerId}|${memoKey}`

/** A position tried again from the day's summary; `counts`: it had no
 * outcome yet (skipped), so this try is its result for the day; `key`:
 * this replay, so a second one starts fresh. */
interface Replay {
  id: string
  counts: boolean
  key: string
}

/** A free-practice position with the batch it came in. */
interface FreeEntry {
  item: PracticeItem
  batch: string
}

type NavFocus = 'previous' | 'next' | null

interface DailyPlace {
  index: number
  view: number | null
  replay: Replay | null
}

interface FreePlace {
  entries: FreeEntry[]
  index: number
  view: number | null
}

const remembered: {
  daily: (DailyPlace & { playerId: string; day: string }) | null
  free: (FreePlace & { playerId: string; filtersKey: string }) | null
  /** The positions of a finished batch, carried into the next one. */
  freeCarry: { playerId: string; filtersKey: string; entries: FreeEntry[] } | null
} = { daily: null, free: null, freeCarry: null }

const dailyToken = (p: DailyPlace) => `${p.index}.${p.view ?? ''}.${p.replay?.key ?? ''}`

const freeToken = (p: FreePlace) =>
  `${p.entries.length ? p.entries[p.entries.length - 1].batch : ''}.${p.index}.${p.view ?? ''}`

const freeKey = (e: FreeEntry) => `${e.batch}:${e.item.game_id}:${e.item.ply}`

/** Keeps ?puzzle= on the session's place (replacing the history entry). */
function useShownParam(token: string) {
  const [params, setParams] = useSearchParams()
  useEffect(() => {
    if (params.get(SHOWN_PARAM) === token) return
    setParams((prev) => {
      const next = new URLSearchParams(prev)
      next.set(SHOWN_PARAM, token)
      return next
    }, { replace: true })
  }, [token, params, setParams])
}

/** What is announced when an earlier position comes on screen. */
function lookBackLabel(shown: number, total: number): string {
  return `Position ${shown + 1} of ${total}, looking back.`
}

function LookingBack() {
  return (
    <span
      className="inline-block text-xs px-2 py-0.5 rounded-full border ml-2"
      style={{ ...CARD_STYLE, color: 'var(--text-secondary)' }}
    >
      Looking back
    </span>
  )
}

export default function Practice() {
  usePageWidth('wide')
  const { id } = useParams<{ id: string }>()
  const playerId = id!
  const [range, setRange] = useTimeRange()
  const [timeClass, setTimeClass] = useTimeClass()

  // Selections live in the URL, so other pages can link to a filtered set
  // (?motif=fork, ?phase=endgame, ?opening=...&color=black). Unknown values
  // are ignored rather than sent (the backend would answer 422).
  const [params, setParams] = useSearchParams()
  const phaseParam = params.get('phase')
  const phase = isPhase(phaseParam) ? phaseParam : undefined
  const motifParam = params.get('motif')
  const motif = isMotif(motifParam) ? motifParam : undefined
  const opening = params.get('opening')?.trim() || undefined
  const colorParam = params.get('color')
  // The colour only narrows an opening (you can meet an opening from both sides).
  const color = opening && (colorParam === 'white' || colorParam === 'black') ? colorParam : undefined
  // The practice group whose progress over time is open (?progress=motif:fork).
  const group = parseGroup(params.get(PROGRESS_PARAM))
  const modeParam = params.get('mode')
  const mode: Mode = modeParam === 'today' || modeParam === 'free'
    ? modeParam
    : (phaseParam || motifParam || opening ? 'free' : 'today')

  const setParam = (changes: Record<string, string | null>) => {
    const next = new URLSearchParams(params)
    // Another mode or filter: the finished puzzle is no longer the one shown.
    next.delete(SHOWN_PARAM)
    for (const [key, value] of Object.entries(changes)) {
      if (value) next.set(key, value)
      else next.delete(key)
    }
    setParams(next, { replace: true })
  }

  // Opening or closing a group touches nothing else (not the puzzle in view).
  const [focusGroup, setFocusGroup] = useState(false)
  const setGroup = (g: PracticeGroup | null) => {
    setFocusGroup(g != null)
    setParams((prev) => {
      const next = new URLSearchParams(prev)
      if (g) next.set(PROGRESS_PARAM, `${g.kind}:${g.key}`)
      else next.delete(PROGRESS_PARAM)
      return next
    }, { replace: true })
  }
  const toggleGroup = (g: PracticeGroup) =>
    setGroup(group && group.kind === g.kind && group.key === g.key ? null : g)
  const closeGroup = () => {
    const row = group ? document.getElementById(groupRowId(group)) : null
    setGroup(null)
    row?.focus()
  }

  // A new batch for the same filters remounts the session (see loadMore).
  const [batchNo, setBatchNo] = useState(0)
  // What the screen reader hears after a move ("Correct: ...", "Hint: ...").
  const [announcement, setAnnouncement] = useState('')

  const queueQuery = useQuery({
    queryKey: ['practice', playerId, range, timeClass, phase, motif, opening, color],
    queryFn: () => getPractice(playerId, { range, timeClass, phase, motif, opening, color }, BATCH_SIZE),
    enabled: !!id && mode === 'free',
    // Returning to filters you used before must not serve a batch you
    // already went through; and the batch on screen is the session's own
    // copy, so focus refetches would only shift the counts.
    gcTime: 0,
    refetchOnWindowFocus: false,
  })
  const queue = queueQuery.data
  const filtersKey = JSON.stringify([playerId, range, timeClass, phase ?? '', motif ?? '', opening ?? '', color ?? ''])
  const sessionKey = `${filtersKey}#${batchNo}`

  return (
    <div>
      <BackButton to={`/players/${playerId}`} label="Dashboard" />
      <h1 className="text-2xl font-bold mb-2" style={{ color: 'var(--text-primary)' }}>
        Practice
      </h1>
      <p className="mb-3 max-w-4xl" style={{ color: 'var(--text-secondary)' }}>
        Positions from your own games where you went wrong. Find the move you missed.
      </p>

      <div className="flex items-center gap-3 mb-2 flex-wrap">
        <SegmentedControl<Mode>
          label="Practice mode"
          size="md"
          value={mode}
          onChange={(v) => { setAnnouncement(''); setParam({ mode: v }) }}
          options={[
            { value: 'today', label: "Today's 10", title: 'A fixed set of positions for today' },
            { value: 'free', label: 'Free practice', title: 'Pick positions with filters, as many as you like' },
          ]}
        />
      </div>
      <p className="text-sm mb-4 max-w-4xl" style={{ color: 'var(--text-muted)' }}>
        {mode === 'today'
          ? "Today's 10 is picked from all your analysed games: the range, tempo, phase and motif filters of free practice don't apply to it."
          : "Free practice: pick positions with the filters. It doesn't change today's set; your answers do count for when a position comes back."}
      </p>

      {/* The one live region of the page: results of a move are announced here. */}
      <div role="status" aria-live="polite" className="sr-only">{announcement}</div>

      {mode === 'today' ? (
        <div className="grid grid-cols-1 xl:grid-cols-[minmax(0,1fr)_300px] gap-6 items-start">
          <div className="min-w-0">
            <DailyPractice playerId={playerId} announce={setAnnouncement} />
          </div>
          <ProgressPanel playerId={playerId} queue={undefined} openGroup={group} onToggleGroup={toggleGroup} />
        </div>
      ) : (
        <>
          {/* Two wrapping rows of filter groups (the app-wide Range and
              Tempo, then this page's Phase and Motif): each label stays with
              its controls, so a label never ends a line on its own. */}
          <div className="filter-row mb-3">
            <RangeTempoFilters
              range={range}
              onRangeChange={setRange}
              timeClass={timeClass}
              onTimeClassChange={setTimeClass}
            />
          </div>
          <div className="filter-row mb-5">
            <FilterGroup label="Phase">
              <SegmentedControl<Phase | 'all'>
                label="Phase"
                value={phase ?? 'all'}
                onChange={(v) => setParam({ phase: v === 'all' ? null : v })}
                options={[
                  { value: 'all', label: 'All' },
                  ...PHASES.map((p) => ({ value: p, label: PHASE_LABEL[p] })),
                ]}
              />
            </FilterGroup>
            <FilterGroup label="Motif" htmlFor="practice-motif">
              <select
                id="practice-motif"
                value={motif ?? ''}
                aria-describedby={motif ? 'practice-motif-help' : undefined}
                onChange={(e) => setParam({ motif: e.target.value || null })}
                className={`px-2 py-1 text-sm rounded-md border max-w-full ${FOCUS}`}
                style={{ background: 'var(--bg-card)', borderColor: 'var(--border)', color: 'var(--text-primary)' }}
              >
                <option value="">All motifs</option>
                {MOTIFS.map((m) => (
                  <option key={m} value={m}>{motifLabel(m)}</option>
                ))}
              </select>
            </FilterGroup>
            {opening && (
              <span
                className="inline-flex items-center gap-1 text-xs pl-2.5 pr-1 py-0.5 rounded-full border min-w-0"
                style={{ ...CARD_STYLE, color: 'var(--text-secondary)' }}
              >
                Opening: <span style={{ color: 'var(--text-primary)' }}>{opening}</span>
                {color && ` (as ${color})`}
                <button
                  type="button"
                  onClick={() => setParam({ opening: null, color: null })}
                  aria-label="Remove the opening filter"
                  title="Remove the opening filter"
                  className={`ml-0.5 w-5 h-5 rounded-full inline-flex items-center justify-center hover:text-indigo-400 ${FOCUS}`}
                >
                  <span aria-hidden>×</span>
                </button>
              </span>
            )}
          </div>
          {/* What the chosen motif means (a title on an <option> isn't
              shown reliably). You picked it yourself, so it gives nothing away. */}
          {motif && (
            <p id="practice-motif-help" className="text-xs -mt-3 mb-5 max-w-4xl" style={{ color: 'var(--text-secondary)' }}>
              <MotifExplanation motif={motif} />
            </p>
          )}

          <div className="grid grid-cols-1 xl:grid-cols-[minmax(0,1fr)_300px] gap-6 items-start">
            <div className="min-w-0">
              {queueQuery.isLoading ? (
                <PuzzleSkeleton />
              ) : !queue ? (
                queueQuery.isError ? (
                  <QueryError
                    message="Couldn't load the practice positions."
                    error={queueQuery.error}
                    onRetry={() => queueQuery.refetch()}
                  />
                ) : null
              ) : (
                <PracticeSession
                  key={sessionKey}
                  playerId={playerId}
                  filtersKey={filtersKey}
                  queue={queue}
                  fetchedAt={queueQuery.dataUpdatedAt}
                  refetch={() => queueQuery.refetch()}
                  onFresh={() => setBatchNo((n) => n + 1)}
                  announce={setAnnouncement}
                />
              )}
            </div>
            <ProgressPanel playerId={playerId} queue={queue} openGroup={group} onToggleGroup={toggleGroup} />
          </div>
        </>
      )}

      {group && (
        <PracticeOverTime
          key={`${group.kind}:${group.key}`}
          playerId={playerId}
          group={group}
          focusOnOpen={focusGroup}
          onClose={closeGroup}
        />
      )}
    </div>
  )
}

// --- Today's 10 ------------------------------------------------------------------

const OUTCOME_LABEL: Record<PracticeDailyOutcome, string> = {
  correct: 'Right at once',
  solved: 'Found on a later try',
  revealed: 'Solution shown',
  skipped: 'Skipped',
}

// Why a position is in today's set, as the status tag of the puzzle (the
// focus group is said in the line above the puzzle).
const SOURCE_KIND: Record<PracticeDailyItem['source'], PracticeStatus> = {
  again: 'again',
  review: 'review',
  focus: 'new',
  new: 'new',
}

function DailyHeader({ daily }: { daily: PracticeDaily }) {
  return (
    <h2 className="text-lg font-semibold mb-3" style={{ color: 'var(--text-primary)' }}>
      Today&apos;s {daily.started ? daily.items.length : daily.size}
    </h2>
  )
}

function DailyPractice({ playerId, announce }: { playerId: string; announce: (text: string) => void }) {
  const queryClient = useQueryClient()
  const query = useQuery({
    queryKey: ['practiceDaily', playerId],
    queryFn: () => getPracticeDaily(playerId),
    // The set on screen must not change under you (it doesn't, but a
    // refetch after midnight would bring the next day's).
    refetchOnWindowFocus: false,
  })
  const start = useMutation({
    mutationFn: () => startPracticeDaily(playerId),
    onSuccess: (data) => queryClient.setQueryData(['practiceDaily', playerId], data),
  })

  if (query.isLoading) {
    // Whether today's set is started is not known yet: the heading, the
    // streak and a card, as the page shows before and after a set.
    return (
      <LoadingRegion label="Loading...">
        <SkeletonText className="text-lg font-semibold w-28 mb-3" />
        <SkeletonCard className="p-4 mb-4 h-[154px]">
          <div className="flex items-start justify-between gap-4">
            <div>
              <SkeletonText className="text-3xl font-bold w-44" />
              <SkeletonText className="text-sm w-24" />
            </div>
            <div className="hidden sm:flex gap-1">
              {[0, 1, 2, 3, 4, 5, 6].map((i) => <Skeleton key={i} className="size-7 rounded-full" />)}
            </div>
          </div>
          <SkeletonText className="text-sm w-72 max-w-full mt-3" />
        </SkeletonCard>
        <SkeletonCard className="p-4 space-y-3">
          <SkeletonText className="font-semibold w-40" />
          <SkeletonText className="text-sm w-full max-w-xl" />
          <SkeletonText className="text-sm w-2/3" />
          <Skeleton className="h-[34px] w-40 rounded-md" />
        </SkeletonCard>
      </LoadingRegion>
    )
  }
  // A failed background refetch keeps the set on screen (and the puzzle in it).
  if (!query.data) {
    return query.isError ? (
      <QueryError
        message="Couldn't load today's practice set."
        error={query.error}
        onRetry={() => query.refetch()}
      />
    ) : null
  }
  const daily = query.data

  if (daily.started && daily.items.length > 0) {
    return (
      <div>
        <DailyHeader daily={daily} />
        <DailySession key={daily.day} playerId={playerId} daily={daily} fetchedAt={query.dataUpdatedAt}
          announce={announce} />
      </div>
    )
  }

  const available = daily.available ?? 0
  const focus = focusLabel(daily.focus)
  return (
    <div>
      <DailyHeader daily={daily} />
      {(daily.total ?? 0) > 0 && (
        <div className="mb-4">
          <StreakBlock daily={daily} fetchedAt={query.dataUpdatedAt} />
        </div>
      )}
      {available === 0 && (daily.total ?? 0) === 0 ? (
        <AnalysisEmpty playerId={playerId}>
          No practice positions yet. They come from your mistakes, blunders
          and misses in analysed games.
        </AnalysisEmpty>
      ) : available === 0 ? (
        <div className="rounded-lg border p-4" style={CARD_STYLE}>
          <p className="font-semibold mb-1" style={{ color: 'var(--text-primary)' }}>All caught up</p>
          <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>
            You have practised every position and none is due again yet.
          </p>
          <button type="button" onClick={() => query.refetch()} disabled={query.isFetching}
            className={`${BUTTON} mt-3`}>
            {query.isFetching ? 'Checking…' : 'Check again'}
          </button>
        </div>
      ) : (
        <div className="rounded-lg border p-4 space-y-3" style={CARD_STYLE}>
          <p className="text-sm max-w-4xl" style={{ color: 'var(--text-secondary)' }}>
            {available === daily.size ? 'Ten positions' : `${available} position${available === 1 ? '' : 's'}`}{' '}
            for today: first the ones due again (the ones you missed last time
            first), then new ones: up to half of the remaining places
            {focus ? (
              <> from <b style={{ color: 'var(--text-primary)' }}>
                {daily.focus?.kind === 'motif' ? <MotifName motif={daily.focus.key} /> : focus}
              </b></>
            ) : null}
            {daily.focus?.basis === 'practice'
              ? ' (where you score lowest in practice)'
              : daily.focus?.basis === 'games' ? ' (where most of your errors are)' : ''},
            the others spread over phases and motifs. At most two come from
            the same game.
          </p>
          {available < daily.size && (
            <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>
              Only {available} position{available === 1 ? ' is' : 's are'} available
              today, so the set is shorter.
            </p>
          )}
          <p className="text-xs" style={{ color: 'var(--text-muted)' }}>
            The set stays the same all day, also when you leave this page or
            restart the app.
          </p>
          <button type="button" onClick={() => start.mutate()} disabled={start.isPending}
            className={PRIMARY}>
            {start.isPending ? 'Picking positions…' : `Start today's ${available === daily.size ? '10' : available}`}
          </button>
          {start.isError && (
            <div className="-mx-3 -mb-3">
              <QueryError compact message="Couldn't start today's set." error={start.error} onRetry={() => start.mutate()} />
            </div>
          )}
        </div>
      )}
    </div>
  )
}

/** The position after `index` that has no outcome yet; the set's length
 * when there is none (the summary). */
function nextOpen(items: PracticeDailyItem[], index: number): number {
  const k = items.findIndex((it, i) => i > index && it.outcome === null)
  return k === -1 ? items.length : k
}

const dailyKey = (day: string, itemId: string) => `${day}:${itemId}`

/** An earlier position of today's set as it ended: from memory when it was
 * done since the app started (with your answer), else from its stored
 * outcome. A skipped one is shown without the solution: it can still be
 * tried again from the summary. */
function dailyReview(playerId: string, day: string, it: PracticeDailyItem): PuzzleState {
  const kept = puzzleStates.get(stateKey(playerId, dailyKey(day, it.id)))
  if (kept && kept.status !== 'solving') return kept
  const base = { tries: it.tries ?? 0, hintUsed: false, lastCheck: null, record: null }
  if (it.outcome === 'correct' || it.outcome === 'solved') {
    return { ...base, status: 'solved', feedback: { tone: 'good', text: `${OUTCOME_LABEL[it.outcome]}.` } }
  }
  if (it.outcome === 'revealed') {
    return { ...base, status: 'revealed', feedback: { tone: 'info', text: `Solution: ${it.item.best.san}.` } }
  }
  return {
    ...base,
    status: 'solving',
    feedback: {
      tone: 'info',
      text: it.outcome === 'skipped'
        ? 'Skipped: not solved. You can try it again from the summary at the end of the set.'
        : 'Not done yet.',
    },
  }
}

function DailySession({
  playerId,
  daily,
  fetchedAt,
  announce,
}: {
  playerId: string
  daily: PracticeDaily
  /** When `daily` was fetched (for "comes up in …"). */
  fetchedAt: number
  announce: (text: string) => void
}) {
  const queryClient = useQueryClient()
  const from = useFromHere()
  const [params] = useSearchParams()
  const items = daily.items
  // Back from a game (the URL names the place): where the session was;
  // else the first position without an outcome (coming back later).
  const [start] = useState<DailyPlace>(() => {
    const d = remembered.daily
    if (d && d.playerId === playerId && d.day === daily.day && params.get(SHOWN_PARAM) === dailyToken(d)) {
      const replayId = d.replay?.id
      const valid = d.index <= items.length
        && (d.view === null || d.view < d.index)
        && (replayId === undefined || items.some((it) => it.id === replayId))
      if (valid) return d
    }
    return { index: nextOpen(items, -1), view: null, replay: null }
  })
  // The position you are on; the earlier one on screen while looking back.
  const [index, setIndex] = useState(start.index)
  const [view, setView] = useState<number | null>(start.view)
  // Fixed when the replay starts, so the note doesn't change once the try is saved.
  const [replay, setReplay] = useState<Replay | null>(start.replay)
  const [navFocus, setNavFocus] = useState<NavFocus>(null)
  const [skip, setSkip] = useState<{ busy: boolean; error: unknown }>({ busy: false, error: null })

  useShownParam(dailyToken({ index, view, replay }))
  useEffect(() => {
    remembered.daily = { playerId, day: daily.day, index, view, replay }
  }, [playerId, daily.day, index, view, replay])

  const store = (data: PracticeDaily) => {
    queryClient.setQueryData(['practiceDaily', playerId], data)
    void queryClient.invalidateQueries({ queryKey: ['practice', playerId] })
  }
  // The daily outcome, and with it the practice attempt (one request).
  const saveOutcome = (itemId: string, attempt: PracticeAttemptInput) =>
    recordPracticeDailyOutcome(playerId, itemId, {
      outcome: attempt.correct ? 'correct' : attempt.solved ? 'solved' : 'revealed',
      tries: attempt.tries,
      hint_used: attempt.hint_used,
    }).then(store)

  const goTo = (next: number) => {
    announce('')
    setNavFocus(null)
    setIndex(next)
    if (next >= items.length) {
      const first = items.filter((it) => it.outcome === 'correct').length
      announce(`Today's set is done: ${first} of ${items.length} right at the first move.`)
    }
  }

  const skipItem = (item: PracticeDailyItem, tries: number, hintUsed: boolean) => {
    setSkip({ busy: true, error: null })
    recordPracticeDailyOutcome(playerId, item.id, { outcome: 'skipped', tries, hint_used: hintUsed })
      .then((data) => {
        store(data)
        setSkip({ busy: false, error: null })
        goTo(nextOpen(data.items, index))
      })
      .catch((error: unknown) => setSkip({ busy: false, error }))
  }

  // Looking back: `v` an earlier position, null the one you are on.
  const look = (v: number | null, focus: NavFocus) => {
    setView(v)
    setNavFocus(focus)
    announce(v !== null
      ? lookBackLabel(v, items.length)
      : index < items.length ? `Position ${index + 1} of ${items.length}, the one you are on.` : "Today's result.")
  }
  const shown = view ?? index
  const onPrevious = shown > 0 ? () => look(shown - 1, 'previous') : null

  // The streak, compact, above a puzzle (the summary shows the full block).
  const streakLine = (
    <div className="mb-3">
      <StreakBlock daily={daily} fetchedAt={fetchedAt} variant="compact" />
    </div>
  )

  const replayed = replay ? items.find((it) => it.id === replay.id) : undefined
  if (replay && replayed) {
    const { counts } = replay
    return (
      <div>
        {streakLine}
        <p className="text-xs mb-2" style={{ color: 'var(--text-muted)' }}>
          Position {replayed.position} of {items.length} again.{' '}
          {counts
            ? "This one wasn't done yet, so this try counts for today's set."
            : "Today's result stays as it was; this try counts for when the position comes back."}
        </p>
        <Puzzle
          key={`replay:${replay.key}`}
          item={replayed.item}
          memoKey={`replay:${replay.key}`}
          playerId={playerId}
          engineCheck={daily.engine_check}
          engineNote={daily.engine_note}
          announce={announce}
          onRecord={counts ? (a) => saveOutcome(replayed.id, a) : undefined}
          onNext={() => { announce(''); setReplay(null) }}
          onSkip={() => { announce(''); setReplay(null) }}
          skipTitle="Back to the summary without recording anything"
          skipLabel="Back"
          nextLabel="Back to the summary"
        />
      </div>
    )
  }

  const counter = (
    <p className="text-sm mb-2" style={{ color: 'var(--text-secondary)' }}>
      <b style={{ color: 'var(--text-primary)' }}>{shown + 1} of {items.length}</b>
      {view !== null && <LookingBack />}
      <span style={{ color: 'var(--text-muted)' }}>
        {view !== null && (index < items.length ? ` · you are at ${index + 1}` : ' · set finished')}
        {' · '}{daily.done} done{items[shown]?.source === 'focus' && isPhaseFocus(items[shown].focus)
          ? ` · from ${focusLabel(items[shown].focus)}` : ''}
      </span>
    </p>
  )

  if (view !== null && items[view]) {
    const it = items[view]
    return (
      <div>
        {streakLine}
        {counter}
        <Puzzle
          key={`look:${it.id}`}
          item={it.item}
          memoKey={dailyKey(daily.day, it.id)}
          review={dailyReview(playerId, daily.day, it)}
          statusKind={SOURCE_KIND[it.source]}
          playerId={playerId}
          engineCheck={daily.engine_check}
          engineNote={daily.engine_note}
          announce={announce}
          onNext={() => look(view + 1 >= index ? null : view + 1, 'next')}
          onSkip={() => {}}
          onPrevious={onPrevious}
          onCurrent={view < index - 1 ? () => look(null, null) : undefined}
          focusNav={navFocus}
          nextLabel={view + 1 >= items.length ? "Today's result" : 'Next'}
        />
      </div>
    )
  }

  if (index >= items.length) {
    return (
      <DailySummary
        playerId={playerId}
        daily={daily}
        fetchedAt={fetchedAt}
        from={from}
        onPrevious={items.length > 0 ? () => look(items.length - 1, 'previous') : undefined}
        onReplay={(it) => {
          setNavFocus(null)
          // The time of the click names this replay (a later one starts fresh).
          setReplay({ id: it.id, counts: it.outcome === null || it.outcome === 'skipped', key: `${it.id}.${Date.now()}` })
        }}
      />
    )
  }

  const current = items[index]
  return (
    <div>
      {streakLine}
      {counter}
      {skip.error != null && (
        <div className="-mx-3">
          <QueryError compact message="Couldn't skip this position." error={skip.error} />
        </div>
      )}
      <Puzzle
        key={current.id}
        item={current.item}
        memoKey={dailyKey(daily.day, current.id)}
        statusKind={SOURCE_KIND[current.source]}
        playerId={playerId}
        engineCheck={daily.engine_check}
        engineNote={daily.engine_note}
        announce={announce}
        onRecord={(a) => saveOutcome(current.id, a)}
        onNext={() => goTo(nextOpen(items, index))}
        onSkip={(tries, hintUsed) => skipItem(current, tries, hintUsed)}
        onPrevious={onPrevious}
        focusNav={navFocus}
        skipBusy={skip.busy}
        skipTitle="Go to the next position; counts as not solved in today's set"
        nextLabel={index + 1 >= items.length ? "See today's result" : 'Next'}
      />
    </div>
  )
}

function DailySummary({
  playerId,
  daily,
  fetchedAt,
  from,
  onReplay,
  onPrevious,
}: {
  playerId: string
  daily: PracticeDaily
  fetchedAt: number
  from: string
  onReplay: (item: PracticeDailyItem) => void
  /** Look back at the positions of the set, from the last one. */
  onPrevious?: () => void
}) {
  const items = daily.items
  const notFirst = items.filter((it) => it.outcome !== 'correct')
  return (
    // Capped on a wide page, so the buttons of a row (ml-auto) stay near its
    // text; wider than the column at 1280, so nothing changes there.
    <div className="space-y-4 max-w-5xl">
      {/* The streak with today's place in it (and, when today counts, a word on it). */}
      <StreakBlock daily={daily} fetchedAt={fetchedAt} confirm />
      <div className="rounded-lg border p-4 space-y-3" style={CARD_STYLE}>
        <p className="font-semibold" style={{ color: 'var(--text-primary)' }}>
          Today&apos;s set is done
        </p>
        <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>
          <b style={{ color: 'var(--text-primary)' }}>{daily.first_try} of {items.length}</b>{' '}
          right at the first move.
        </p>

        {notFirst.length > 0 && (
          <div>
            <p className="text-xs uppercase tracking-wide mb-1" style={{ color: 'var(--text-muted)' }}>
              Not right at once
            </p>
            <ul className="space-y-1.5">
              {notFirst.map((it) => (
                // The number in a column of its own, so it stays beside the
                // text when the text or the buttons wrap.
                <li key={it.id} className="grid grid-cols-[1.5rem_minmax(0,1fr)] gap-x-3 items-baseline text-sm">
                  <span className="font-mono" style={{ color: 'var(--text-muted)' }}>{it.position}.</span>
                  <div className="min-w-0 flex items-center gap-x-3 gap-y-1 flex-wrap">
                    <span className="min-w-0" style={{ color: 'var(--text-secondary)' }}>
                      {it.item.user_color === 'white' ? 'White' : 'Black'} to move · you played{' '}
                      <span className="font-mono" style={{ color: 'var(--text-primary)' }}>
                        {moveText(it.item.ply, it.item.played.san)}
                      </span>
                      {' · '}
                      <span style={{ color: it.outcome === 'solved' ? 'var(--text-secondary)' : 'var(--text-danger)' }}>
                        {it.outcome ? OUTCOME_LABEL[it.outcome] : 'Not saved'}
                      </span>
                    </span>
                    <span className="flex items-center gap-3 ml-auto">
                      <button type="button" onClick={() => onReplay(it)} className={BUTTON}>
                        Try again
                      </button>
                      <Link
                        to={gameHref(it.item.game_id, beforeMove(it.item.ply))}
                        state={{ from }}
                        className={`text-sm text-indigo-400 hover:text-indigo-300 rounded ${FOCUS}`}
                      >
                        Open the game →
                      </Link>
                    </span>
                  </div>
                </li>
              ))}
            </ul>
          </div>
        )}

        {onPrevious && (
          <button type="button" onClick={onPrevious} className={BUTTON}
            title="Look back at the positions of today's set, from the last one; they are only shown, nothing is saved">
            ← Look back at the positions
          </button>
        )}

        <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>
          A new set comes tomorrow. Want more today?{' '}
          <Link to={practiceHref(playerId, { mode: 'free' })} className={`text-indigo-400 hover:text-indigo-300 rounded ${FOCUS}`}>
            Free practice
          </Link>
          {' · '}
          <Link to={`/players/${playerId}`} className={`text-indigo-400 hover:text-indigo-300 rounded ${FOCUS}`}>
            Back to the dashboard
          </Link>
        </p>
      </div>
    </div>
  )
}

// --- Free practice ------------------------------------------------------------------

/** An earlier free-practice position as it ended (a skipped one without
 * the solution). */
function freeReview(playerId: string, e: FreeEntry): PuzzleState {
  const kept = puzzleStates.get(stateKey(playerId, freeKey(e)))
  if (kept && kept.status !== 'solving') return kept
  return {
    status: 'solving',
    tries: kept?.tries ?? 0,
    hintUsed: false,
    lastCheck: null,
    feedback: { tone: 'info', text: 'Skipped: not solved.' },
    record: null,
  }
}

// The positions of this visit, walked through in order, ten at a time. A
// new batch remounts the session on the fresh queue and carries the
// positions done so far, so you can look back at them. `queue` is the latest
// answer of the queue query (its counts and engine status may move on in the
// background); the positions are the ones it held when the batch started.
function PracticeSession({
  playerId,
  filtersKey,
  queue,
  fetchedAt,
  refetch,
  onFresh,
  announce,
}: {
  playerId: string
  /** The filters of this session (without the batch counter). */
  filtersKey: string
  queue: PracticeQueue
  fetchedAt: number
  refetch: () => Promise<{ isError: boolean; error: unknown }>
  onFresh: () => void
  announce: (text: string) => void
}) {
  const [params] = useSearchParams()
  // Back from a game (the URL names the place): the session as it was (the
  // queue has moved on meanwhile). Else the fetched batch, after the
  // positions of the batches before it in this visit.
  const [start] = useState<FreePlace & { emptyBatch: boolean }>(() => {
    const f = remembered.free
    if (f && f.playerId === playerId && f.filtersKey === filtersKey && params.get(SHOWN_PARAM) === freeToken(f)) {
      return { ...f, emptyBatch: f.index >= f.entries.length }
    }
    const c = remembered.freeCarry
    const carried = c && c.playerId === playerId && c.filtersKey === filtersKey ? c.entries : []
    const batch = String(fetchedAt)
    return {
      entries: [...carried, ...queue.items.map((item) => ({ item, batch }))],
      index: carried.length,
      view: null,
      emptyBatch: queue.items.length === 0,
    }
  })
  const entries = start.entries
  // The position you are on; the earlier one on screen while looking back.
  const [index, setIndex] = useState(start.index)
  const [view, setView] = useState<number | null>(start.view)
  const [navFocus, setNavFocus] = useState<NavFocus>(null)
  const [loadingMore, setLoadingMore] = useState(false)
  const [moreError, setMoreError] = useState<unknown>(null)

  useShownParam(freeToken({ entries, index, view }))
  useEffect(() => {
    remembered.free = { playerId, filtersKey, entries, index, view }
  }, [playerId, filtersKey, entries, index, view])
  // The carried positions are in this session now.
  useEffect(() => {
    remembered.freeCarry = null
  }, [])

  // Fetch a fresh batch; on success the parent remounts this session on it,
  // with the positions so far carried over (and not this session restored).
  const loadMore = () => {
    setLoadingMore(true)
    setMoreError(null)
    void refetch().then((r) => {
      setLoadingMore(false)
      if (r.isError) {
        setMoreError(r.error)
        return
      }
      // Every caller has finished the batch (and `index` here may be the
      // one before the last), so all of it is carried.
      remembered.freeCarry = { playerId, filtersKey, entries }
      remembered.free = null
      onFresh()
    })
  }

  const advance = () => {
    announce('')
    setNavFocus(null)
    const next = index + 1
    setIndex(next)
    if (next >= entries.length) loadMore()
  }

  // Looking back: `v` an earlier position, null the one you are on.
  const look = (v: number | null, focus: NavFocus) => {
    setView(v)
    setNavFocus(focus)
    announce(v !== null
      ? lookBackLabel(v, entries.length)
      : index < entries.length ? `Position ${index + 1} of ${entries.length}, the one you are on.` : '')
  }
  const shown = view ?? index
  const onPrevious = shown > 0 ? () => look(shown - 1, 'previous') : null

  const counter = (
    <p className="text-xs mb-2" style={{ color: 'var(--text-muted)' }}>
      Position {shown + 1} of {entries.length} in this session
      {view !== null && <LookingBack />}
      {view !== null && index < entries.length && ` · you are at ${index + 1}`}
    </p>
  )

  if (view !== null && entries[view]) {
    const e = entries[view]
    return (
      <div>
        {counter}
        <Puzzle
          key={`look:${freeKey(e)}`}
          item={e.item}
          memoKey={freeKey(e)}
          review={freeReview(playerId, e)}
          playerId={playerId}
          engineCheck={queue.engine_check}
          engineNote={queue.engine_note}
          announce={announce}
          onNext={() => look(view + 1 >= index ? null : view + 1, 'next')}
          onSkip={() => {}}
          onPrevious={onPrevious}
          onCurrent={view < index - 1 ? () => look(null, null) : undefined}
          focusNav={navFocus}
        />
      </div>
    )
  }

  if (index >= entries.length) {
    if (!start.emptyBatch) {
      return (
        <div className="rounded-lg border p-4" style={CARD_STYLE}>
          {moreError != null ? (
            <>
              <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>
                You went through this batch.
              </p>
              <div className="-mx-3 mt-1">
                <QueryError
                  compact
                  message="Couldn't load the next positions."
                  error={moreError}
                  onRetry={loadMore}
                />
              </div>
            </>
          ) : (
            <p style={{ color: 'var(--text-secondary)' }}>Loading the next positions...</p>
          )}
        </div>
      )
    }
    if (queue.total === 0 && entries.length === 0) {
      return (
        <AnalysisEmpty playerId={playerId}>
          No practice positions for these filters. Positions come from your
          mistakes, blunders and misses in analysed games; pick a wider range,
          another tempo, or fewer filters.
        </AnalysisEmpty>
      )
    }
    return (
      <div className="rounded-lg border p-4" style={CARD_STYLE}>
        {queue.due === 0 ? (
          <>
            <p className="font-semibold mb-1" style={{ color: 'var(--text-primary)' }}>
              All caught up
            </p>
            <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>
              Nothing is due right now for these filters
              ({queue.total.toLocaleString()} position{queue.total === 1 ? '' : 's'} in all).
              {queue.next_due_at
                ? ` The next one comes up ${formatDueIn(queue.next_due_at, fetchedAt)}.`
                : ''}
            </p>
          </>
        ) : (
          <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>
            {queue.due.toLocaleString()} position{queue.due === 1 ? ' is' : 's are'} ready.
          </p>
        )}
        <div className="flex items-center gap-2 flex-wrap mt-3">
          <button type="button" onClick={loadMore} disabled={loadingMore} className={BUTTON}>
            {loadingMore ? 'Checking…' : queue.due === 0 ? 'Check again' : 'Load them'}
          </button>
          {onPrevious && (
            <button type="button" onClick={onPrevious} className={BUTTON}
              title="Look back at the last position of this session; it is only shown, nothing is saved">
              ← Previous position
            </button>
          )}
        </div>
        {moreError != null && (
          <div className="mt-2 -mx-3">
            <QueryError compact message="Couldn't load the positions." error={moreError} />
          </div>
        )}
      </div>
    )
  }

  const e = entries[index]
  return (
    <div>
      {counter}
      <Puzzle
        key={freeKey(e)}
        item={e.item}
        memoKey={freeKey(e)}
        playerId={playerId}
        engineCheck={queue.engine_check}
        engineNote={queue.engine_note}
        announce={announce}
        onNext={advance}
        onSkip={advance}
        onPrevious={onPrevious}
        focusNav={navFocus}
      />
    </div>
  )
}

// --- one position ---------------------------------------------------------------------

type Status = 'solving' | 'checking' | 'solved' | 'revealed'
type Tone = 'good' | 'bad' | 'info'

const TONE_COLOR: Record<Tone, string> = {
  good: 'var(--success)',
  bad: 'var(--text-danger)',
  info: 'var(--text-primary)',
}

const MAX_TRIES = 3

// The tag above a puzzle: why it is here, in the same words in both modes
// (Today's 10 passes the reason the position is in the set).
const STATUS_TAG: Record<PracticeStatus, { label: string; note?: string }> = {
  new: { label: 'New' },
  again: { label: 'Again', note: 'missed last time' },
  review: { label: 'Review', note: 'right last time' },
}

/** One of the dots that count the tries: filled when used, a thick ring
 * for the try you are on, a thin ring for the ones left. */
function tryDotStyle(i: number, used: number): CSSProperties {
  if (i < used) return { background: 'var(--text-secondary)' }
  if (i === used) return { boxShadow: 'inset 0 0 0 2px var(--text-primary)' }
  return { boxShadow: 'inset 0 0 0 1.5px var(--text-muted)' }
}

function Puzzle({
  item,
  memoKey,
  review,
  statusKind,
  playerId,
  engineCheck,
  engineNote,
  announce,
  onNext,
  onSkip,
  onRecord,
  onPrevious,
  onCurrent,
  focusNav = null,
  skipBusy = false,
  skipTitle = 'Go to the next position without recording anything',
  skipLabel = 'Skip',
  nextLabel = 'Next',
}: {
  item: PracticeItem
  /** Names this puzzle within its session (its state is kept under it). */
  memoKey: string
  /** Looking back: the puzzle as it ended, only shown (nothing is played or saved). */
  review?: PuzzleState
  /** Overrides the tag next to "White to move" (default: the item's status). */
  statusKind?: PracticeStatus
  playerId: string
  engineCheck: boolean
  engineNote: string | null
  announce: (text: string) => void
  onNext: () => void
  /** Skip while solving, after `tries` wrong moves. */
  onSkip: (tries: number, hintUsed: boolean) => void
  /** Stores the finished attempt (default: a free-practice attempt). */
  onRecord?: (attempt: PracticeAttemptInput) => Promise<unknown>
  /** Look back at the position before; null at the first, no button without it. */
  onPrevious?: (() => void) | null
  /** Back to the position you are on (looking back more than one step). */
  onCurrent?: () => void
  /** The navigation button to focus when the puzzle appears. */
  focusNav?: NavFocus
  skipBusy?: boolean
  skipTitle?: string
  skipLabel?: string
  nextLabel?: string
}) {
  const queryClient = useQueryClient()
  const from = useFromHere()
  const key = stateKey(playerId, memoKey)
  const readOnly = review !== undefined

  // As it was left (see "coming back, looking back"), or new.
  const [initial] = useState<PuzzleState | null>(() => review ?? puzzleStates.get(key) ?? null)
  const startedDone = initial !== null && initial.status !== 'solving'
  const [status, setStatus] = useState<Status>(initial?.status ?? 'solving')
  // Moves played so far (every one before the end was wrong).
  const [tries, setTries] = useState(initial?.tries ?? 0)
  const [hintUsed, setHintUsed] = useState(initial?.hintUsed ?? false)
  // The move being checked, shown on the board meanwhile.
  const [pending, setPending] = useState<{ fen: string; from: string; to: string } | null>(null)
  const [feedback, setFeedback] = useState<{ tone: Tone; text: string } | null>(initial?.feedback ?? null)
  const [lastCheck, setLastCheck] = useState<PracticeCheck | null>(initial?.lastCheck ?? null)
  const [checkError, setCheckError] = useState<unknown>(null)
  const [selected, setSelected] = useState<string | null>(null)
  // After the end: how many moves of the engine's line are on the board.
  const [lineIndex, setLineIndex] = useState(0)
  const [record, setRecord] = useState<{ attempt: PracticeAttemptInput; error: unknown } | null>(
    initial?.record ?? null,
  )
  const recorded = useRef(readOnly || startedDone)
  // The buttons the page shortcuts press (H, S, N, P).
  const hintRef = useRef<HTMLButtonElement>(null)
  const solutionRef = useRef<HTMLButtonElement>(null)
  const skipRef = useRef<HTMLButtonElement>(null)
  const nextRef = useRef<HTMLButtonElement>(null)
  const prevRef = useRef<HTMLButtonElement>(null)
  // The typed move: a field that stays hidden until asked for (M or the
  // "Type a move" button), closed again with Escape. Closed for every new
  // position.
  const [typing, setTyping] = useState(false)
  const [typed, setTyped] = useState('')
  const [typedError, setTypedError] = useState<string | null>(null)
  const moveFieldRef = useRef<HTMLInputElement>(null)
  const moveToggleRef = useRef<HTMLButtonElement>(null)
  // Where the keyboard focus was when the field was opened (back there on Escape).
  const returnFocusRef = useRef<HTMLElement | null>(null)
  const moveFieldId = useId()

  // How big the board may be (--board-fit on the grid below).
  const { gridRef, style: gridStyle } = useBoardFit()

  const done = status === 'solved' || status === 'revealed'
  // Moves can be played: your own puzzle, not over, no move being checked.
  const playable = !readOnly && status === 'solving'
  const line = useMemo(() => buildLine(item.fen, item.best.line_san), [item.fen, item.best.line_san])
  const sideToMove = item.user_color === 'white' ? 'White' : 'Black'
  // In words as well as on the board (the highlighted square).
  const hintText = `Hint: move your ${item.best.piece} on ${item.best.from_square}.`

  // Keep the state for when you come back to this puzzle (not while a move
  // is checked: that ends in a state of its own).
  useEffect(() => {
    if (readOnly || status === 'checking') return
    puzzleStates.set(key, { status, tries, hintUsed, lastCheck, feedback, record })
  }, [readOnly, key, status, tries, hintUsed, lastCheck, feedback, record])

  const say = (tone: Tone, text: string, spoken = text) => {
    setFeedback({ tone, text })
    announce(spoken)
  }

  const sendRecord = (attempt: PracticeAttemptInput) => {
    setRecord({ attempt, error: null })
    const save = onRecord ?? ((a: PracticeAttemptInput) => recordPracticeAttempt(playerId, a))
    save(attempt)
      .then(() => queryClient.invalidateQueries({ queryKey: ['practiceProgress', playerId] }))
      .catch((error: unknown) => {
        setRecord({ attempt, error })
        // Also when the puzzle is no longer on screen.
        const kept = puzzleStates.get(key)
        if (kept) puzzleStates.set(key, { ...kept, record: { attempt, error } })
      })
  }

  // The puzzle is over: show the answer on the board and store the attempt
  // (once). The board goes back to the puzzle position, with the best move,
  // your move in the game and your own answer marked (see the legend); the
  // buttons under it play the engine's line from there. The state is kept
  // at once, so leaving while the attempt is saved can't lose it.
  const end = (outcome: 'solved' | 'revealed', movesPlayed: number, hint: boolean, check: PracticeCheck | null) => {
    setStatus(outcome)
    setPending(null)
    setSelected(null)
    setLineIndex(0)
    let result: { tone: Tone; text: string }
    if (outcome === 'solved' && check) {
      const text = check.verdict === 'mate'
        ? `Correct: ${check.move_san} is mate.`
        : check.verdict === 'alternative'
          ? `Correct: ${check.move_san} works too. The stored best move was ${item.best.san}.`
          : `Correct: ${check.move_san} is the best move.`
      result = { tone: 'good', text }
    } else {
      const text = `Solution: ${item.best.san}.`
      result = { tone: 'info', text: movesPlayed >= MAX_TRIES ? `Not the move. ${text}` : text }
    }
    say(result.tone, result.text)
    const attempt: PracticeAttemptInput | null = recorded.current ? null : {
      game_id: item.game_id,
      ply: item.ply,
      // "Right at once" means without help: a hint asked before the first
      // move makes it a solve, not a first-try success.
      correct: outcome === 'solved' && movesPlayed === 1 && !hint,
      tries: movesPlayed,
      solved: outcome === 'solved',
      hint_used: hint,
    }
    puzzleStates.set(key, {
      status: outcome,
      tries: movesPlayed,
      hintUsed: hint,
      lastCheck: check ?? lastCheck,
      feedback: result,
      record: attempt ? { attempt, error: null } : record,
    })
    if (!attempt) return
    recorded.current = true
    sendRecord(attempt)
  }

  /** Checks a move (dragged, clicked or typed) and counts it as a try;
   * false when it could not be checked (then it is no try). */
  const submit = async (move: Move): Promise<boolean> => {
    const n = tries + 1
    setStatus('checking')
    setPending({ fen: move.after, from: move.from, to: move.to })
    setSelected(null)
    setCheckError(null)
    let res: PracticeCheck
    try {
      res = await checkPracticeMove(item.game_id, item.ply, move.lan)
    } catch (error) {
      // Not counted as a try: the move was never judged.
      setCheckError(error)
      setPending(null)
      setStatus('solving')
      return false
    }
    setTries(n)
    setLastCheck(res)
    if (res.correct) {
      end('solved', n, hintUsed, res)
      return true
    }
    if (n >= MAX_TRIES) {
      end('revealed', n, true, res)
      return true
    }
    setPending(null)
    setStatus('solving')
    // The hint comes by itself before the last try (or was asked for).
    const hint = hintUsed || n === MAX_TRIES - 1
    if (hint) setHintUsed(true)
    const left = MAX_TRIES - n
    say(
      'bad',
      hint ? `${res.move_san}: not the move. ${hintText}` : `${res.move_san}: not the move — try again.`,
      `${res.move_san} is not the move. ${hint ? hintText : 'Try again.'} ${left} ${left === 1 ? 'try' : 'tries'} left.`,
    )
    return true
  }

  // The same hint as after the second wrong move, asked for earlier.
  const showHint = () => {
    if (!playable || hintUsed) return
    setHintUsed(true)
    const wrong = lastCheck && !lastCheck.correct ? lastCheck.move_san : null
    say(wrong ? 'bad' : 'info', wrong ? `${wrong}: not the move. ${hintText}` : hintText, hintText)
  }

  const tryMove = (fromSq: string, toSq: string): boolean => {
    if (!playable) return false
    const move = makeMove(item.fen, fromSq, toSq)
    if (!move) return false
    void submit(move)
    return true
  }

  const onPieceDrop = ({ sourceSquare, targetSquare }: PieceDropHandlerArgs): boolean => {
    if (!targetSquare) return false
    return tryMove(sourceSquare, targetSquare)
  }

  const onSquareClick = ({ square, piece }: SquareHandlerArgs) => {
    if (!playable) return
    if (selected && selected !== square) {
      if (tryMove(selected, square)) return
    }
    setSelected(piece && square !== selected ? square : null)
  }

  // The typed move. The field is there while the puzzle is not over, also
  // while a move is checked (read-only then, so it keeps the focus); it
  // opens focused (autoFocus), or takes the focus again when already open.
  const openMoveField = () => {
    if (done || readOnly) return
    if (typing) {
      moveFieldRef.current?.focus()
      moveFieldRef.current?.select()
      return
    }
    const active = document.activeElement
    returnFocusRef.current = active instanceof HTMLElement && active !== document.body ? active : null
    setTyping(true)
  }

  // Closes the field; the focus goes back to where it was when the field
  // opened, or to the button that opens it when that is gone or disabled.
  const closeMoveField = () => {
    const back = returnFocusRef.current
    returnFocusRef.current = null
    const usable = back && back.isConnected && !(back instanceof HTMLButtonElement && back.disabled)
    ;(usable ? back : moveToggleRef.current)?.focus()
    // An error said aloud would otherwise not be said again after reopening.
    if (typedError) announce('')
    setTyping(false)
    setTyped('')
    setTypedError(null)
  }

  // Enter: an unreadable or illegal move is an error at the field (not a
  // try); a legal one goes the way of a dragged move. The text stays while
  // the move is checked and is cleared once it is judged, so after a wrong
  // move the next one can be typed at once.
  const onTypedSubmit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault()
    // Also after a click on Play: the next try is typed in the field.
    moveFieldRef.current?.focus()
    if (!playable) return
    const raw = typed.trim()
    const parsed = parseTypedMove(item.fen, typed)
    if ('error' in parsed) {
      const shown = raw.length > 24 ? `${raw.slice(0, 24)}…` : raw
      const text = parsed.error === 'empty'
        ? 'Type a move first, for example Nf3 or g1f3.'
        : parsed.error === 'unreadable'
          ? `Can't read "${shown}" as a move. Write it like Nf3, exd5, O-O, e8=N or g1f3.`
          : `"${shown}" is not a legal move here.`
      setTypedError(text)
      announce(text)
      return
    }
    setTypedError(null)
    void submit(parsed.move).then((judged) => {
      if (judged) setTyped('')
    })
  }

  const onMoveFieldKey = (e: ReactKeyboardEvent<HTMLFormElement>) => {
    if (e.key !== 'Escape') return
    e.preventDefault()
    closeMoveField()
  }

  // Shortcuts: H the hint, S the solution, N skip (Next once it is over or
  // while looking back), P the previous position, M the typed move. They
  // press the button, so a disabled button stays disabled. Not while typing
  // in a field (so "Nf3" or "h4" in the move field never skips or hints),
  // not for a held key (that would run on into the next puzzle) and not
  // while a piece is picked up with the keyboard.
  const onShortcut = useEffectEvent((e: KeyboardEvent) => {
    if (e.ctrlKey || e.metaKey || e.altKey || e.repeat || e.defaultPrevented) return
    const el = e.target instanceof HTMLElement ? e.target : null
    if (el && (
      el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.tagName === 'SELECT' || el.isContentEditable
    )) return
    if (el?.closest('[aria-roledescription="draggable"][aria-pressed="true"]')) return
    const k = e.key.toLowerCase()
    if (k === 'm') {
      if (done || readOnly) return
      // Keeps the "m" out of the field that takes the focus.
      e.preventDefault()
      openMoveField()
      return
    }
    const button = k === 'h' ? hintRef.current
      : k === 's' ? solutionRef.current
        : k === 'n' ? (done || readOnly ? nextRef.current : skipRef.current)
          : k === 'p' ? prevRef.current
            : null
    if (!button || button.disabled || button.getAttribute('aria-disabled') === 'true') return
    e.preventDefault()
    button.click()
  })
  useEffect(() => {
    const handler = (e: KeyboardEvent) => onShortcut(e)
    window.addEventListener('keydown', handler)
    return () => window.removeEventListener('keydown', handler)
  }, [])

  // After Previous or Next the new puzzle takes the keyboard focus on the
  // same kind of button (the other one when that is disabled or absent).
  const focusOnMount = useEffectEvent(() => {
    if (!focusNav) return
    const usable = (b: HTMLButtonElement | null) => (b && !b.disabled ? b : null)
    const target = focusNav === 'next'
      ? usable(nextRef.current) ?? usable(prevRef.current)
      : usable(prevRef.current) ?? usable(nextRef.current)
    target?.focus()
  })
  useEffect(() => {
    focusOnMount()
  }, [])

  const previousButton = (quiet: boolean) => onPrevious !== undefined && (
    <button
      ref={prevRef}
      type="button"
      onClick={onPrevious ?? undefined}
      disabled={!onPrevious || status === 'checking' || skipBusy}
      aria-keyshortcuts="P"
      className={quiet
        ? `px-2 py-1.5 rounded text-sm underline-offset-2 hover:underline disabled:opacity-50 disabled:hover:no-underline ${FOCUS}`
        : BUTTON}
      style={quiet ? { color: 'var(--text-secondary)' } : undefined}
      title={onPrevious
        ? 'Look back at the previous position; it is only shown, nothing is saved (shortcut: P)'
        : 'This is the first position'}
    >
      ← Previous
    </button>
  )

  // What the board shows.
  const atStart = done && lineIndex === 0
  const boardFen = done
    ? (lineIndex === 0 ? item.fen : line[lineIndex - 1].fen)
    : (pending?.fen ?? item.fen)

  const squareStyles: Record<string, CSSProperties> = {}
  const addStyle = (square: string, style: CSSProperties) => {
    squareStyles[square] = { ...squareStyles[square], ...style }
  }
  let lastFrom: string | null = null
  let lastTo: string | null = null
  if (done && lineIndex > 0) {
    lastFrom = line[lineIndex - 1].from
    lastTo = line[lineIndex - 1].to
  } else if (!done && pending) {
    lastFrom = pending.from
    lastTo = pending.to
  } else if (item.last_move && item.last_move.uci.length >= 4) {
    lastFrom = item.last_move.uci.slice(0, 2)
    lastTo = item.last_move.uci.slice(2, 4)
  }
  if (lastFrom) addStyle(lastFrom, { background: LAST_MOVE_TINT })
  if (lastTo) addStyle(lastTo, { background: LAST_MOVE_TINT })
  if (!done && hintUsed) {
    addStyle(item.best.from_square, { background: 'color-mix(in srgb, var(--warning) 50%, transparent)' })
  }
  if (playable && selected) {
    addStyle(selected, { background: SELECTED_TINT })
    try {
      const c = new Chess(item.fen)
      for (const m of c.moves({ square: selected as Square, verbose: true })) {
        addStyle(m.to, c.get(m.to as Square) ? { boxShadow: TARGET_RING } : { background: TARGET_DOT })
      }
    } catch {
      // ignore an impossible selection
    }
  }

  // After the end, on the puzzle position: the best move (green arrow), the
  // move played in the game (red arrow) and, when it was another right move,
  // your answer (ringed squares). Further along the line: its next move.
  const best = atStart ? uciMove(item.fen, item.best.uci) : null
  const played = atStart ? uciMove(item.fen, item.played.uci) : null
  const samePath = !!best && !!played && best.from === played.from && best.to === played.to
  const answer = atStart && status === 'solved' && lastCheck && lastCheck.verdict !== 'best'
    ? uciMove(item.fen, lastCheck.move_uci)
    : null
  let arrows: Arrow[] = []
  if (atStart) {
    if (best) arrows.push({ startSquare: best.from, endSquare: best.to, color: boardColor('arrow-best') })
    if (played && !samePath) {
      arrows.push({ startSquare: played.from, endSquare: played.to, color: boardColor('arrow-played') })
    }
    // The longer arrow first, so a shorter one along the same line is drawn
    // on top of it and stays visible.
    arrows.sort((a, b) => arrowLength(b) - arrowLength(a))
    if (played && samePath) addStyle(played.to, { boxShadow: PLAYED_RING })
    if (answer) {
      addStyle(answer.from, { boxShadow: ANSWER_RING })
      addStyle(answer.to, { boxShadow: ANSWER_RING })
    }
  } else if (done && line[lineIndex]) {
    const next = line[lineIndex]
    arrows = [{ startSquare: next.from, endSquare: next.to, color: boardColor('arrow-best') }]
  }

  // Why only the stored best move counts: the queue's note before the first
  // move, then the note of the last wrong answer (also once that ended it).
  const engineLine = readOnly && !done
    ? null
    : !done && tries === 0
      ? (!engineCheck && engineNote ? engineNote : null)
      : (lastCheck && !lastCheck.correct ? lastCheck.engine_note : null)
  const engineLineEl = engineLine
    ? <p className="text-xs" style={{ color: 'var(--text-muted)' }}>{engineLine}</p>
    : null

  const tag = STATUS_TAG[statusKind ?? item.status] ?? STATUS_TAG.new
  const tagNote = [
    tag.note,
    item.attempts > 0 ? `practised ${item.attempts} time${item.attempts === 1 ? '' : 's'}` : null,
  ].filter(Boolean).join(' · ')
  const currentTry = Math.min(tries + 1, MAX_TRIES)
  const currentButton = onCurrent && (
    <button
      type="button"
      onClick={onCurrent}
      className={`px-2 py-1.5 rounded text-sm underline-offset-2 hover:underline ${FOCUS}`}
      style={{ color: 'var(--text-secondary)' }}
      title="Back to the position you are on"
    >
      Back to current
    </button>
  )

  return (
    // Board and panel (PUZZLE_GRID).
    <div ref={gridRef} className={PUZZLE_GRID} style={gridStyle}>
      {/* The board's width (and with it the buttons and the key under it):
          the column, at most 80% of the window height, rounded down to a
          multiple of 8 px so the board's 8 squares don't fall on sub-pixel
          boundaries (hairline gaps). Without round() the classes apply. */}
      <div className={BOARD_COLUMN} style={BOARD_COLUMN_STYLE}>
        <div className="w-full aspect-square">
          <Chessboard options={{
            position: boardFen,
            boardOrientation: item.user_color,
            allowDragging: playable,
            onPieceDrop,
            onSquareClick,
            squareStyles,
            arrows,
          }} />
        </div>
        {done && line.length > 0 && (
          <div className="flex items-center justify-center gap-2 mt-2">
            <button
              type="button"
              onClick={() => setLineIndex((i) => Math.max(0, i - 1))}
              disabled={lineIndex === 0}
              aria-label="Previous move of the line"
              title="Previous move of the line"
              className={BUTTON}
            >
              <span aria-hidden>◀</span>
            </button>
            <span className="text-xs font-mono min-w-[90px] text-center" style={{ color: 'var(--text-secondary)' }}>
              {lineIndex === 0 ? 'Start' : `Move ${lineIndex} of ${line.length}`}
            </span>
            <button
              type="button"
              onClick={() => setLineIndex((i) => Math.min(line.length, i + 1))}
              disabled={lineIndex >= line.length}
              aria-label="Next move of the line"
              title="Next move of the line"
              className={BUTTON}
            >
              <span aria-hidden>▶</span>
            </button>
          </div>
        )}
        {done && (
          <BoardLegend>
            {atStart ? (
              <>
                {best && (
                  <LegendRow swatch={<ArrowSwatch color="var(--board-arrow-best)" />}>
                    Green arrow: the best move, <span className="font-mono">{item.best.san}</span>
                    {lastCheck?.verdict === 'best' && status === 'solved' ? ' (your answer)' : ''}
                  </LegendRow>
                )}
                {played && (
                  <LegendRow swatch={samePath
                    ? <RingSwatch color="var(--board-arrow-played)" />
                    : <ArrowSwatch color="var(--board-arrow-played)" />}>
                    {samePath ? 'Red outline' : 'Red arrow'}: what you played in the game,{' '}
                    <span className="font-mono">{moveText(item.ply, item.played.san)}</span>
                    {samePath ? ' (same squares as the best move)' : ''}
                  </LegendRow>
                )}
                {answer && lastCheck && (
                  <LegendRow swatch={<RingSwatch color="var(--board-answer-ring)" />}>
                    Ringed squares: your answer, <span className="font-mono">{lastCheck.move_san}</span>
                  </LegendRow>
                )}
                <li style={{ color: 'var(--text-muted)' }}>
                  The board shows the position before the move.
                  {line.length > 0 ? ' ▶ plays the engine line from here.' : ''}
                </li>
              </>
            ) : line[lineIndex] ? (
              <LegendRow swatch={<ArrowSwatch color="var(--board-arrow-best)" />}>
                Green arrow: the next move of the engine line,{' '}
                <span className="font-mono">{line[lineIndex].san}</span>
              </LegendRow>
            ) : (
              <li style={{ color: 'var(--text-muted)' }}>End of the engine line.</li>
            )}
          </BoardLegend>
        )}
      </div>

      <div className="rounded-lg border p-4 space-y-3" style={CARD_STYLE}>
        {/* Who is to move, why the position is here, and the game it is from
            (nothing that gives the answer away: motif and eval come after). */}
        <div className="space-y-1">
          <div className="flex items-center gap-x-2 gap-y-1 flex-wrap">
            <p className="flex items-center gap-2 font-semibold" style={{ color: 'var(--text-primary)' }}>
              <span
                aria-hidden
                className="inline-block w-3.5 h-3.5 rounded-full shrink-0"
                style={{ background: `var(--side-${item.user_color})`, boxShadow: 'inset 0 0 0 1.5px var(--text-muted)' }}
              />
              {sideToMove} to move
            </p>
            <span
              className="text-xs px-2 py-0.5 rounded-full border"
              style={{ ...CARD_STYLE, color: 'var(--text-secondary)' }}
            >
              {tag.label}
            </span>
            {tagNote && (
              <span className="text-xs" style={{ color: 'var(--text-muted)' }}>{tagNote}</span>
            )}
          </div>
          <p className="text-xs" style={{ color: 'var(--text-muted)' }}>
            Your game vs <span style={{ color: 'var(--text-secondary)' }}>{item.opponent}</span>
            {item.opponent_rating != null ? ` (${item.opponent_rating})` : ''}
            {' · '}{timeClassLabel(item.time_class)}
            {' · '}{formatDate(item.played_at)}
            {' · '}{item.opening_name ?? 'Unknown opening'}{item.eco ? ` (${item.eco})` : ''}
            {item.phase ? ` · ${PHASE_LABEL[item.phase] ?? item.phase}` : ''}
          </p>
        </div>

        {!done && readOnly && (
          <>
            {item.last_move && (
              <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>
                Your opponent played{' '}
                <span className="font-mono font-semibold" style={{ color: 'var(--text-primary)' }}>
                  {moveText(item.ply - 1, item.last_move.san)}
                </span>.
              </p>
            )}
            {feedback && (
              <p className="text-sm font-semibold" style={{ color: TONE_COLOR[feedback.tone] }}>
                {feedback.text}
              </p>
            )}
            <div className="flex items-center gap-2 flex-wrap">
              {previousButton(false)}
              <button ref={nextRef} type="button" onClick={onNext} aria-keyshortcuts="N"
                title={`${nextLabel} (shortcut: N)`} className={PRIMARY}>
                {nextLabel}
              </button>
              {currentButton}
            </div>
          </>
        )}

        {!done && !readOnly && (
          <>
            <div>
              {item.last_move && (
                <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>
                  Your opponent played{' '}
                  <span className="font-mono font-semibold" style={{ color: 'var(--text-primary)' }}>
                    {moveText(item.ply - 1, item.last_move.san)}
                  </span>.
                </p>
              )}
              <p className="text-lg font-semibold" style={{ color: 'var(--text-primary)' }}>
                Find the best move.
              </p>
            </div>

            {/* The tries and what the last one got, in a space of fixed
                height so the buttons stay put. Not a live region: results
                are spoken through the page's one live region (announce). */}
            <div>
              <div className="flex items-center gap-2 text-xs" style={{ color: 'var(--text-secondary)' }}>
                <span aria-hidden className="flex gap-1">
                  {Array.from({ length: MAX_TRIES }, (_, i) => (
                    <span key={i} className="inline-block w-2.5 h-2.5 rounded-full" style={tryDotStyle(i, tries)} />
                  ))}
                </span>
                <span>Try {currentTry} of {MAX_TRIES}{currentTry === MAX_TRIES ? ' (last)' : ''}</span>
              </div>
              <div className="mt-1.5 min-h-[2.5rem]">
                {status === 'checking' ? (
                  <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>Checking your move…</p>
                ) : feedback ? (
                  <p className="text-sm font-semibold" style={{ color: TONE_COLOR[feedback.tone] }}>
                    {feedback.text}
                  </p>
                ) : tries === 0 ? (
                  <p className="text-xs" style={{ color: 'var(--text-muted)' }}>
                    Drag a piece, or click it and then its target square; or press M to type the move.
                  </p>
                ) : null}
              </div>
            </div>

            <div className="flex items-center gap-2 flex-wrap">
              <button
                ref={hintRef}
                type="button"
                onClick={showHint}
                disabled={!playable || skipBusy}
                // Not disabled once shown, so the keyboard focus stays on it.
                aria-disabled={hintUsed ? true : undefined}
                aria-keyshortcuts="H"
                className={`${BUTTON} aria-disabled:cursor-default aria-disabled:hover:border-[var(--border)]`}
                style={hintUsed ? { color: 'var(--text-muted)' } : undefined}
                title={hintUsed
                  ? 'The hint is on the board: the piece to move is highlighted'
                  : 'Highlights the piece that has to move; the attempt is saved as one with a hint (shortcut: H)'}
              >
                {hintUsed ? 'Hint shown' : 'Hint'}
              </button>
              <button
                ref={solutionRef}
                type="button"
                onClick={() => end('revealed', tries, hintUsed, null)}
                disabled={!playable || skipBusy}
                aria-keyshortcuts="S"
                className={BUTTON}
                title="Gives up on this position: it counts as not solved (shortcut: S)"
              >
                Show solution
              </button>
              <span className="ml-auto" />
              {previousButton(true)}
              <button
                ref={skipRef}
                type="button"
                onClick={() => onSkip(tries, hintUsed)}
                disabled={!playable || skipBusy}
                aria-keyshortcuts="N"
                className={`px-2 py-1.5 rounded text-sm underline-offset-2 hover:underline disabled:opacity-50 disabled:hover:no-underline ${FOCUS}`}
                style={{ color: 'var(--text-secondary)' }}
                title={`${skipTitle} (shortcut: N)`}
              >
                {skipBusy ? 'Skipping…' : skipLabel}
              </button>
            </div>

            {/* The typed move, under the buttons so opening it moves
                nothing above. The only way to promote to another piece
                than a queen. */}
            <div>
              <button
                ref={moveToggleRef}
                type="button"
                onClick={() => {
                  if (!typing) {
                    openMoveField()
                    return
                  }
                  // Closed with this button: the focus stays on it.
                  returnFocusRef.current = null
                  closeMoveField()
                }}
                aria-expanded={typing}
                aria-controls={typing ? `${moveFieldId}-form` : undefined}
                aria-keyshortcuts="M"
                className={`-ml-2 inline-flex items-center px-2 py-1 rounded text-xs underline-offset-2 hover:underline ${FOCUS}`}
                style={{ color: 'var(--text-secondary)' }}
                title="Type your move instead of playing it on the board; also the way to promote to another piece than a queen (shortcut: M)"
              >
                <DisclosureArrow open={typing} />Type a move
              </button>
              {typing && (
                <form id={`${moveFieldId}-form`} onSubmit={onTypedSubmit} onKeyDown={onMoveFieldKey}
                  noValidate className="mt-1 space-y-1">
                  <label htmlFor={moveFieldId} className="block text-xs" style={{ color: 'var(--text-secondary)' }}>
                    Your move
                  </label>
                  <div className="flex gap-2">
                    <input
                      ref={moveFieldRef}
                      id={moveFieldId}
                      value={typed}
                      onChange={(e) => {
                        setTyped(e.target.value)
                        if (typedError) {
                          setTypedError(null)
                          // So the same error, made again, is spoken again.
                          announce('')
                        }
                      }}
                      // It opens on request (M or the button above), so the
                      // focus goes into it.
                      autoFocus
                      // Read-only, not disabled, while a move is checked: a
                      // disabled field would drop the keyboard focus.
                      readOnly={!playable}
                      aria-busy={status === 'checking' ? true : undefined}
                      autoComplete="off"
                      spellCheck={false}
                      enterKeyHint="go"
                      placeholder="Nf3, O-O, e8=N, g1f3"
                      aria-invalid={typedError ? true : undefined}
                      aria-describedby={`${moveFieldId}-help${typedError ? ` ${moveFieldId}-error` : ''}`}
                      className={`flex-1 min-w-0 max-w-[14rem] px-3 py-1.5 text-sm rounded-md border font-mono ${FOCUS}`}
                      style={{
                        background: 'var(--bg-primary)',
                        borderColor: typedError ? 'var(--text-danger)' : 'var(--border)',
                        color: 'var(--text-primary)',
                      }}
                    />
                    <button type="submit" aria-disabled={!playable ? true : undefined}
                      className={`${BUTTON} aria-disabled:opacity-50 aria-disabled:hover:border-[var(--border)]`}>
                      Play
                    </button>
                  </div>
                  {typedError && (
                    <p id={`${moveFieldId}-error`} className="text-xs" style={{ color: 'var(--text-danger)' }}>
                      {typedError}
                    </p>
                  )}
                  <p id={`${moveFieldId}-help`} className="text-xs" style={{ color: 'var(--text-muted)' }}>
                    SAN or UCI. Enter plays it, Escape closes the field. To promote to another piece than
                    a queen, name it: e8=N or e7e8n.
                  </p>
                </form>
              )}
            </div>

            {checkError != null && (
              <div className="-mx-3">
                <QueryError compact message="Couldn't check that move. Try it again." error={checkError} />
              </div>
            )}
            {engineLineEl}
          </>
        )}

        {done && (
          <>
            {engineLineEl}
            {feedback && (
              <p className="text-sm font-semibold" style={{ color: TONE_COLOR[feedback.tone] }}>
                {feedback.text}
              </p>
            )}
            <AfterPuzzle
              item={item}
              line={line}
              lineIndex={lineIndex}
              onJump={setLineIndex}
              check={status === 'solved' ? lastCheck : null}
              from={from}
            />
            {!readOnly && record?.error != null && (
              <div className="-mx-3">
                <QueryError
                  compact
                  message="Couldn't save this attempt."
                  error={record.error}
                  onRetry={() => sendRecord(record.attempt)}
                />
              </div>
            )}
            <div className="flex items-center gap-2 flex-wrap">
              {previousButton(false)}
              <button
                ref={nextRef}
                type="button"
                onClick={onNext}
                // Only when the puzzle has just ended here, not when it
                // comes back finished (that keeps the focus as it was).
                autoFocus={!startedDone}
                aria-keyshortcuts="N"
                title={`${nextLabel} (shortcut: N)`}
                className={PRIMARY}
              >
                {nextLabel}
              </button>
              {currentButton}
            </div>
          </>
        )}
      </div>
    </div>
  )
}

// The key under the board once a puzzle is over. Every entry names its move
// in words, so it reads without telling the colours apart.
function BoardLegend({ children }: { children: ReactNode }) {
  return (
    <ul className="mt-2 space-y-1 text-xs" style={{ color: 'var(--text-secondary)' }}
      aria-label="What the board shows">
      {children}
    </ul>
  )
}

function LegendRow({ swatch, children }: { swatch: ReactNode; children: ReactNode }) {
  return (
    <li className="flex items-center gap-2">
      <span aria-hidden className="inline-flex w-5 justify-center shrink-0">{swatch}</span>
      <span>{children}</span>
    </li>
  )
}

function ArrowSwatch({ color }: { color: string }) {
  return <span className="inline-block w-5 h-1.5 rounded-full" style={{ background: color }} />
}

function RingSwatch({ color }: { color: string }) {
  return <span className="inline-block w-3.5 h-3.5 rounded-sm" style={{ boxShadow: `inset 0 0 0 2px ${color}` }} />
}

// What the puzzle was about, shown only once it is over: the engine's line,
// what you played in the game and the motifs. (The game it is from is in
// the line under "White to move", from the start.)
function AfterPuzzle({
  item,
  line,
  lineIndex,
  onJump,
  check,
  from,
}: {
  item: PracticeItem
  line: LineStep[]
  lineIndex: number
  onJump: (index: number) => void
  check: PracticeCheck | null
  from: string
}) {
  const sign = item.user_color === 'white' ? 1 : -1
  const lossCp = item.played.cp_loss
  return (
    <div className="space-y-3 text-sm">
      {check?.verdict === 'alternative' && (
        <p style={{ color: 'var(--text-secondary)' }}>
          The engine rates your move <span className="font-mono">{check.move_san}</span> about
          as good as the stored best move <span className="font-mono">{item.best.san}</span>.
        </p>
      )}

      {line.length > 0 && (
        <div>
          <p className="text-xs uppercase tracking-wide mb-1" style={{ color: 'var(--text-muted)' }}>
            Engine line
          </p>
          <p className="font-mono leading-7" style={{ color: 'var(--text-primary)' }}>
            {line.map((step, i) => {
              const prefix = linePrefix(item.ply, i)
              const current = lineIndex === i + 1
              return (
                <span key={i} className="whitespace-nowrap">
                  {prefix && <span style={{ color: 'var(--text-muted)' }}>{prefix} </span>}
                  <button
                    type="button"
                    onClick={() => onJump(i + 1)}
                    aria-pressed={current}
                    aria-label={`Show the position after ${prefix} ${step.san}`}
                    className={`px-1 rounded hover:text-indigo-400 ${FOCUS}`}
                    style={current ? { background: 'var(--bg-hover)', fontWeight: 700 } : undefined}
                  >
                    {step.san}
                  </button>{' '}
                </span>
              )
            })}
          </p>
        </div>
      )}

      <div>
        <p className="text-xs uppercase tracking-wide mb-1" style={{ color: 'var(--text-muted)' }}>
          In the game
        </p>
        <p className="flex items-center gap-2 flex-wrap" style={{ color: 'var(--text-secondary)' }}>
          You played
          <span className="font-mono" style={{ color: 'var(--text-primary)' }}>
            {moveText(item.ply, item.played.san)}
          </span>
          <ClassificationBadge classification={item.played.classification} />
          {Math.abs(lossCp) < MATE_SCALE_CP && (
            <span title="What the move cost, in pawns">
              cost <span className="font-mono" style={{ color: 'var(--text-primary)' }}>
                −{(lossCp / 100).toFixed(2)}
              </span>
            </span>
          )}
        </p>
        <p className="text-xs mt-1" style={{ color: 'var(--text-muted)' }}>
          Eval from your side: {formatUserEval(sign * item.played.eval_before_cp)} before,{' '}
          {formatUserEval(sign * item.played.eval_after_cp)} after your move.
        </p>
      </div>

      {item.motifs.length > 0 && (
        <div className="flex items-center gap-1.5 flex-wrap">
          <span className="text-xs uppercase tracking-wide mr-1" style={{ color: 'var(--text-muted)' }}>
            Motifs
          </span>
          {item.motifs.map((m) => (
            <span
              key={m}
              className="text-xs px-2 py-0.5 rounded"
              style={{ color: motifColor(m), background: tint(motifColor(m), 15) }}
            >
              <MotifName motif={m} />
            </span>
          ))}
        </div>
      )}

      <Link
        to={gameHref(item.game_id, beforeMove(item.ply))}
        state={{ from }}
        className={`inline-block text-sm text-indigo-400 hover:text-indigo-300 rounded ${FOCUS}`}
      >
        Open the game at this position →
      </Link>
    </div>
  )
}

function ProgressPanel({
  playerId,
  queue,
  openGroup,
  onToggleGroup,
}: {
  playerId: string
  queue: PracticeQueue | undefined
  openGroup: PracticeGroup | null
  onToggleGroup: (g: PracticeGroup) => void
}) {
  const query = useQuery({
    queryKey: ['practiceProgress', playerId],
    queryFn: () => getPracticeProgress(playerId),
  })
  const p = query.data

  return (
    <aside className="rounded-lg border p-4 text-sm space-y-3" style={CARD_STYLE} aria-labelledby="practice-progress">
      <h2 id="practice-progress" className="font-semibold" style={{ color: 'var(--text-primary)' }}>
        Your progress
      </h2>

      {queue && (
        <p style={{ color: 'var(--text-secondary)' }}>
          <b style={{ color: 'var(--text-primary)' }}>{queue.due.toLocaleString()}</b> ready now
          ({queue.new.toLocaleString()} new) of {queue.total.toLocaleString()} position{queue.total === 1 ? '' : 's'}
          {' '}for these filters.
        </p>
      )}

      {query.isLoading ? (
        <LoadingRegion label="Loading..." className="space-y-3">
          <div className="grid grid-cols-3 gap-2">
            {[0, 1, 2].map((i) => (
              <div key={i} className="flex flex-col items-center">
                <SkeletonText className="text-xs w-14" />
                <SkeletonText className="text-lg font-bold w-10" />
              </div>
            ))}
          </div>
          {[5, 3].map((rows, i) => (
            <div key={i}>
              <SkeletonText className="text-xs w-20 mb-1" />
              <div className="space-y-0.5">
                {Array.from({ length: rows }, (_, j) => (
                  <div key={j} className="flex justify-between gap-3 py-0.5">
                    <SkeletonText className="w-32" />
                    <SkeletonText className="w-24" />
                  </div>
                ))}
              </div>
            </div>
          ))}
          <div className="text-xs">
            <SkeletonText className="w-full" />
            <SkeletonText className="w-24" />
          </div>
        </LoadingRegion>
      ) : query.isError ? (
        <div className="-mx-3 -mb-3">
          <QueryError compact message="Couldn't load your progress." error={query.error} onRetry={() => query.refetch()} />
        </div>
      ) : p && p.attempts === 0 ? (
        <p style={{ color: 'var(--text-secondary)' }}>
          Each position is one where you made a mistake, blunder or miss in an
          analysed game. Find the better move: you get three tries, with a hint
          after the second. A position you miss comes back after ten minutes;
          one you get right at once comes back after a day, then three, nine
          and more.
        </p>
      ) : p ? (
        <>
          <dl className="grid grid-cols-3 gap-2 text-center">
            <Stat label="Positions" value={p.positions.toLocaleString()} />
            <Stat label="Attempts" value={p.attempts.toLocaleString()} />
            <Stat label="Right at once" value={shareText(p.share)} />
          </dl>
          <TallyList
            title="By motif"
            openGroup={openGroup}
            onToggle={onToggleGroup}
            rows={p.by_motif.map((r) => ({
              group: { kind: 'motif', key: r.motif },
              color: motifColor(r.motif),
              t: r,
            }))}
          />
          <TallyList
            title="By phase"
            openGroup={openGroup}
            onToggle={onToggleGroup}
            rows={p.by_phase.map((r) => ({ group: { kind: 'phase', key: r.phase }, t: r }))}
          />
          {(p.by_motif.length > 0 || p.by_phase.length > 0) && (
            <p className="text-xs" style={{ color: 'var(--text-muted)' }}>
              Open a motif or phase to see it over time, in practice and in your games.
            </p>
          )}
        </>
      ) : null}
    </aside>
  )
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <dt className="text-xs" style={{ color: 'var(--text-muted)' }}>{label}</dt>
      <dd className="text-lg font-bold" style={{ color: 'var(--text-primary)' }}>{value}</dd>
    </div>
  )
}

interface TallyRowData {
  group: PracticeGroup
  color?: string
  t: PracticeTally
}

function TallyList({
  title,
  rows,
  openGroup,
  onToggle,
}: {
  title: string
  rows: TallyRowData[]
  openGroup: PracticeGroup | null
  onToggle: (g: PracticeGroup) => void
}) {
  if (rows.length === 0) return null
  return (
    <div>
      <p className="text-xs uppercase tracking-wide mb-1" style={{ color: 'var(--text-muted)' }}>{title}</p>
      <ul className="space-y-0.5 -mx-1.5">
        {rows.map((r) => (
          <li key={r.group.key}>
            <TallyRow
              r={r}
              open={!!openGroup && openGroup.kind === r.group.kind && openGroup.key === r.group.key}
              onToggle={() => onToggle(r.group)}
            />
          </li>
        ))}
      </ul>
    </div>
  )
}

// A row of the tally opens the group over time. The whole row is the
// button, so a motif's explanation comes from useMotifHostTip (hover or
// keyboard focus), not from a control inside the button.
function TallyRow({ r, open, onToggle }: { r: TallyRowData; open: boolean; onToggle: () => void }) {
  const motifs = r.group.kind === 'motif' ? [r.group.key] : []
  const { hostProps, anchorRef, nodes } = useMotifHostTip(motifs, { hoverHost: true })
  const label = groupTitle(r.group)
  return (
    <button
      type="button"
      id={groupRowId(r.group)}
      onClick={onToggle}
      aria-expanded={open}
      aria-controls={open ? 'practice-over-time' : undefined}
      aria-label={`${label}: ${plural(r.t.attempts, 'attempt')}, ${shareText(r.t.share)} right at once. ${open ? 'Hide' : 'Show'} it over time`}
      className={`w-full flex justify-between gap-2 px-1.5 py-0.5 rounded text-left transition-colors ${open ? '' : 'hover:bg-raised'} ${FOCUS}`}
      style={{
        background: open ? 'var(--bg-hover)' : undefined,
        boxShadow: open ? 'inset 3px 0 0 var(--accent-bg)' : undefined,
      }}
      {...hostProps}
    >
      <span
        ref={anchorRef}
        className={`truncate min-w-0 ${nodes ? 'underline decoration-dotted underline-offset-2' : ''}`}
        style={{ color: r.color ?? 'var(--text-primary)' }}
      >
        {label}
      </span>
      <span className="whitespace-nowrap" style={{ color: 'var(--text-secondary)' }}>
        {r.t.attempts} attempt{r.t.attempts === 1 ? '' : 's'}
        <b className="ml-2 inline-block w-10 text-right" style={{ color: 'var(--text-primary)' }}>
          {shareText(r.t.share)}
        </b>
      </span>
      {nodes}
    </button>
  )
}
