import { useMemo, useRef, useState, type CSSProperties, type FormEvent, type ReactNode } from 'react'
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
  type PracticeDailyOutcome, type PracticeItem, type PracticeQueue, type PracticeTally,
} from '../api/client'
import BackButton from '../components/BackButton'
import RangeTempoFilters from '../components/RangeTempoFilters'
import SegmentedControl from '../components/SegmentedControl'
import QueryError from '../components/QueryError'
import AnalysisEmpty from '../components/AnalysisEmpty'
import ClassificationBadge from '../components/ClassificationBadge'
import { useTimeRange } from '../lib/useTimeRange'
import { useTimeClass } from '../lib/useTimeClass'
import { beforeMove, gameHref, practiceHref, useFromHere } from '../lib/gameLinks'
import { MOTIFS, isMotif, motifLabel } from '../lib/motifs'
import { boardColor, motifColor, tint } from '../lib/palette'
import { formatDate, formatDueIn, formatUserEval, streakText } from '../lib/format'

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
const BUTTON = `px-3 py-1.5 rounded border text-sm transition-colors hover:border-indigo-500 disabled:opacity-50 disabled:hover:border-[var(--border)] ${FOCUS}`
const BUTTON_STYLE = { borderColor: 'var(--border)', color: 'var(--text-secondary)', background: 'var(--bg-card)' }
const PRIMARY = `px-4 py-1.5 rounded text-sm font-semibold transition-opacity hover:opacity-90 disabled:opacity-50 ${FOCUS}`
const PRIMARY_STYLE = { background: 'var(--accent-bg)', color: 'var(--on-accent)' }
const CARD_STYLE = { background: 'var(--bg-card)', borderColor: 'var(--border)' }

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

/** A move on the board, auto-queening a pawn that reaches the last rank
 * unless `promo` names the piece; null when it is not legal. Castling can
 * also be given as the king taking its own rook ("e1h1"), as the Lichess
 * cloud writes it and as some boards let you drag it. */
function makeMove(fen: string, from: string, to: string, promo?: string): Move | null {
  try {
    const c = new Chess(fen)
    const piece = c.get(from as Square)
    const target = c.get(to as Square)
    if (piece?.type === 'k' && target?.type === 'r' && target.color === piece.color) {
      const flag = to.charCodeAt(0) > from.charCodeAt(0) ? 'k' : 'q'
      const castle = c.moves({ square: from as Square, verbose: true }).find((m) => m.flags.includes(flag))
      return castle ? c.move(castle.san) : null
    }
    let promotion = promo
    if (!promotion && piece?.type === 'p' && (to.endsWith('8') || to.endsWith('1'))) promotion = 'q'
    return c.move({ from, to, promotion })
  } catch {
    return null
  }
}

/** The legal move a UCI string stands for in `fen` (castling in either
 * notation); null when it is not legal there. */
function uciMove(fen: string, uci: string): Move | null {
  const m = /^([a-h][1-8])([a-h][1-8])([qrbn])?$/.exec(uci)
  return m ? makeMove(fen, m[1], m[2], m[3]) : null
}

/** A typed move, in SAN ("Nf3", "exd5", "O-O", "e8=Q") or UCI ("g1f3",
 * "e7e8q", also "e1h1" for castling); null when it can't be read or is not
 * legal. */
function parseTypedMove(fen: string, raw: string): Move | null {
  const text = raw.trim().replace(/[!?]+$/, '').replace(/^0-0-0/, 'O-O-O').replace(/^0-0/, 'O-O')
  if (!text) return null
  try {
    return new Chess(fen).move(text)
  } catch {
    // not SAN; try UCI below
  }
  const uci = /^([a-h][1-8])-?([a-h][1-8])=?([qrbnQRBN])?$/.exec(text)
  return uci ? makeMove(fen, uci[1], uci[2], uci[3]?.toLowerCase()) : null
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

export default function Practice() {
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
  const modeParam = params.get('mode')
  const mode: Mode = modeParam === 'today' || modeParam === 'free'
    ? modeParam
    : (phaseParam || motifParam || opening ? 'free' : 'today')

  const setParam = (changes: Record<string, string | null>) => {
    const next = new URLSearchParams(params)
    for (const [key, value] of Object.entries(changes)) {
      if (value) next.set(key, value)
      else next.delete(key)
    }
    setParams(next, { replace: true })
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
  const sessionKey = `${JSON.stringify([playerId, range, timeClass, phase ?? '', motif ?? '', opening ?? '', color ?? ''])}#${batchNo}`

  return (
    <div>
      <BackButton to={`/players/${playerId}`} label="Dashboard" />
      <h1 className="text-2xl font-bold mb-2" style={{ color: 'var(--text-primary)' }}>
        Practice
      </h1>
      <p className="mb-3" style={{ color: 'var(--text-secondary)' }}>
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
      <p className="text-sm mb-4" style={{ color: 'var(--text-muted)' }}>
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
          <ProgressPanel playerId={playerId} queue={undefined} />
        </div>
      ) : (
        <>
          <div className="flex items-center gap-3 mb-3 flex-wrap">
            <RangeTempoFilters
              range={range}
              onRangeChange={setRange}
              timeClass={timeClass}
              onTimeClassChange={setTimeClass}
            />
          </div>
          <div className="flex items-center gap-3 mb-5 flex-wrap">
            <span className="text-xs uppercase tracking-wide" style={{ color: 'var(--text-muted)' }}>
              Phase
            </span>
            <SegmentedControl<Phase | 'all'>
              label="Phase"
              value={phase ?? 'all'}
              onChange={(v) => setParam({ phase: v === 'all' ? null : v })}
              options={[
                { value: 'all', label: 'All' },
                ...PHASES.map((p) => ({ value: p, label: PHASE_LABEL[p] })),
              ]}
            />
            <label
              htmlFor="practice-motif"
              className="text-xs uppercase tracking-wide ml-2"
              style={{ color: 'var(--text-muted)' }}
            >
              Motif
            </label>
            <select
              id="practice-motif"
              value={motif ?? ''}
              onChange={(e) => setParam({ motif: e.target.value || null })}
              className={`px-2 py-1 text-sm rounded-md border ${FOCUS}`}
              style={{ background: 'var(--bg-card)', borderColor: 'var(--border)', color: 'var(--text-primary)' }}
            >
              <option value="">All motifs</option>
              {MOTIFS.map((m) => (
                <option key={m} value={m}>{motifLabel(m)}</option>
              ))}
            </select>
            {opening && (
              <span
                className="inline-flex items-center gap-1 text-xs pl-2.5 pr-1 py-0.5 rounded-full border"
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

          <div className="grid grid-cols-1 xl:grid-cols-[minmax(0,1fr)_300px] gap-6 items-start">
            <div className="min-w-0">
              {queueQuery.isLoading ? (
                <p style={{ color: 'var(--text-secondary)' }}>Loading...</p>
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
                  queue={queue}
                  fetchedAt={queueQuery.dataUpdatedAt}
                  refetch={() => queueQuery.refetch()}
                  onFresh={() => setBatchNo((n) => n + 1)}
                  announce={setAnnouncement}
                />
              )}
            </div>
            <ProgressPanel playerId={playerId} queue={queue} />
          </div>
        </>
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

const SOURCE_LABEL: Record<PracticeDailyItem['source'], string> = {
  again: 'Missed last time',
  review: 'Review: right last time',
  focus: 'New',
  new: 'New',
}

function DailyHeader({ daily }: { daily: PracticeDaily }) {
  const { streak } = daily
  return (
    <div className="flex items-baseline justify-between gap-2 flex-wrap mb-3">
      <h2 className="text-lg font-semibold" style={{ color: 'var(--text-primary)' }}>
        Today&apos;s {daily.started ? daily.items.length : daily.size}
      </h2>
      <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>
        Streak: <b style={{ color: 'var(--text-primary)' }}>{streakText(streak)}</b>
        {streak.current > 0 && !streak.today_done && ' · do today\'s set to keep it'}
      </p>
    </div>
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

  if (query.isLoading) return <p style={{ color: 'var(--text-secondary)' }}>Loading...</p>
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
        <DailySession key={daily.day} playerId={playerId} daily={daily} announce={announce} />
      </div>
    )
  }

  const available = daily.available ?? 0
  const focus = focusLabel(daily.focus)
  return (
    <div>
      <DailyHeader daily={daily} />
      {available === 0 && (daily.total ?? 0) === 0 ? (
        <AnalysisEmpty playerId={playerId}>
          No practice positions yet. They come from your mistakes, blunders
          and misses in analysed games.
        </AnalysisEmpty>
      ) : available === 0 ? (
        <div className="rounded-lg border p-4" style={CARD_STYLE}>
          <p className="font-semibold mb-1" style={{ color: 'var(--text-primary)' }}>All caught up</p>
          <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>
            You have practised every position and none is due again yet, so
            there is no set for today.
            {daily.next_due_at
              ? ` The next one comes up ${formatDueIn(daily.next_due_at, query.dataUpdatedAt)}.`
              : ''}
          </p>
          <button type="button" onClick={() => query.refetch()} disabled={query.isFetching}
            className={`${BUTTON} mt-3`} style={BUTTON_STYLE}>
            {query.isFetching ? 'Checking…' : 'Check again'}
          </button>
        </div>
      ) : (
        <div className="rounded-lg border p-4 space-y-3" style={CARD_STYLE}>
          <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>
            {available === daily.size ? 'Ten positions' : `${available} position${available === 1 ? '' : 's'}`}{' '}
            for today: first the ones due again (the ones you missed last time
            first), then new ones: up to half of the remaining places
            {focus ? <> from <b style={{ color: 'var(--text-primary)' }}>{focus}</b></> : null}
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
            restart the app. It counts for your streak once every position is
            done and you played a move on at least half of them.
          </p>
          <button type="button" onClick={() => start.mutate()} disabled={start.isPending}
            className={PRIMARY} style={PRIMARY_STYLE}>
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

function DailySession({
  playerId,
  daily,
  announce,
}: {
  playerId: string
  daily: PracticeDaily
  announce: (text: string) => void
}) {
  const queryClient = useQueryClient()
  const from = useFromHere()
  const items = daily.items
  // Starts at the first position without an outcome (coming back later).
  const [index, setIndex] = useState(() => nextOpen(items, -1))
  // A position tried again from the summary; `counts`: it had no outcome
  // yet (skipped), so this try is its result for the day. Fixed when the
  // replay starts, so the note doesn't change once the try is saved.
  const [replay, setReplay] = useState<{ id: string; counts: boolean } | null>(null)
  const [skip, setSkip] = useState<{ busy: boolean; error: unknown }>({ busy: false, error: null })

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

  const replayed = replay ? items.find((it) => it.id === replay.id) : undefined
  if (replay && replayed) {
    const { counts } = replay
    return (
      <div>
        <p className="text-xs mb-2" style={{ color: 'var(--text-muted)' }}>
          Position {replayed.position} of {items.length} again.{' '}
          {counts
            ? "This one wasn't done yet, so this try counts for today's set."
            : "Today's result stays as it was; this try counts for when the position comes back."}
        </p>
        <Puzzle
          key={`replay:${replayed.id}`}
          item={replayed.item}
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

  if (index >= items.length) {
    return (
      <DailySummary
        playerId={playerId}
        daily={daily}
        from={from}
        onReplay={(it) => setReplay({ id: it.id, counts: it.outcome === null || it.outcome === 'skipped' })}
      />
    )
  }

  const current = items[index]
  return (
    <div>
      <p className="text-sm mb-2" style={{ color: 'var(--text-secondary)' }}>
        <b style={{ color: 'var(--text-primary)' }}>{index + 1} of {items.length}</b>
        <span style={{ color: 'var(--text-muted)' }}>
          {' · '}{daily.done} done{current.source === 'focus' && current.focus
            ? ` · from ${focusLabel(current.focus)}` : ''}
        </span>
      </p>
      {skip.error != null && (
        <div className="-mx-3">
          <QueryError compact message="Couldn't skip this position." error={skip.error} />
        </div>
      )}
      <Puzzle
        key={current.id}
        item={current.item}
        statusLabel={SOURCE_LABEL[current.source]}
        playerId={playerId}
        engineCheck={daily.engine_check}
        engineNote={daily.engine_note}
        announce={announce}
        onRecord={(a) => saveOutcome(current.id, a)}
        onNext={() => goTo(nextOpen(items, index))}
        onSkip={(tries, hintUsed) => skipItem(current, tries, hintUsed)}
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
  from,
  onReplay,
}: {
  playerId: string
  daily: PracticeDaily
  from: string
  onReplay: (item: PracticeDailyItem) => void
}) {
  const items = daily.items
  const notFirst = items.filter((it) => it.outcome !== 'correct')
  return (
    <div className="rounded-lg border p-4 space-y-3" style={CARD_STYLE}>
      <p className="font-semibold" style={{ color: 'var(--text-primary)' }}>
        Today&apos;s set is done
      </p>
      <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>
        <b style={{ color: 'var(--text-primary)' }}>{daily.first_try} of {items.length}</b>{' '}
        right at the first move.
      </p>
      <p className="text-sm" style={{ color: daily.completed ? 'var(--success)' : 'var(--text-secondary)' }}>
        {daily.completed
          ? `Today counts for your streak: ${streakText(daily.streak)}.`
          : `Today doesn't count for your streak yet: play a move on at least ${daily.min_tried} of the ${items.length} positions (now ${daily.tried}). Try the skipped ones below.`}
      </p>

      {notFirst.length > 0 && (
        <div>
          <p className="text-xs uppercase tracking-wide mb-1" style={{ color: 'var(--text-muted)' }}>
            Not right at once
          </p>
          <ul className="space-y-1.5">
            {notFirst.map((it) => (
              <li key={it.id} className="flex items-center gap-x-3 gap-y-1 flex-wrap text-sm">
                <span className="font-mono w-6" style={{ color: 'var(--text-muted)' }}>{it.position}.</span>
                <span style={{ color: 'var(--text-secondary)' }}>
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
                  <button type="button" onClick={() => onReplay(it)} className={BUTTON} style={BUTTON_STYLE}>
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
              </li>
            ))}
          </ul>
        </div>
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
  )
}

// --- Free practice ------------------------------------------------------------------

// One batch of positions, walked through in order. `queue` is the latest
// answer of the queue query (its counts and engine status may move on in the
// background); the positions are the ones it held when this batch started.
function PracticeSession({
  playerId,
  queue,
  fetchedAt,
  refetch,
  onFresh,
  announce,
}: {
  playerId: string
  queue: PracticeQueue
  fetchedAt: number
  refetch: () => Promise<{ isError: boolean; error: unknown }>
  onFresh: () => void
  announce: (text: string) => void
}) {
  const [items] = useState(() => queue.items)
  const [index, setIndex] = useState(0)
  const [loadingMore, setLoadingMore] = useState(false)
  const [moreError, setMoreError] = useState<unknown>(null)

  // Fetch a fresh batch; on success the parent remounts this session on it.
  const loadMore = () => {
    setLoadingMore(true)
    setMoreError(null)
    void refetch().then((r) => {
      setLoadingMore(false)
      if (r.isError) setMoreError(r.error)
      else onFresh()
    })
  }

  const advance = () => {
    announce('')
    const next = index + 1
    setIndex(next)
    if (next >= items.length) loadMore()
  }

  if (items.length === 0) {
    if (queue.total === 0) {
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
        <button type="button" onClick={loadMore} disabled={loadingMore} className={`${BUTTON} mt-3`} style={BUTTON_STYLE}>
          {loadingMore ? 'Checking…' : queue.due === 0 ? 'Check again' : 'Load them'}
        </button>
        {moreError != null && (
          <div className="mt-2 -mx-3">
            <QueryError compact message="Couldn't load the positions." error={moreError} />
          </div>
        )}
      </div>
    )
  }

  if (index >= items.length) {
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

  const item = items[index]
  return (
    <div>
      <p className="text-xs mb-2" style={{ color: 'var(--text-muted)' }}>
        Position {index + 1} of {items.length} in this batch
      </p>
      <Puzzle
        key={`${item.game_id}:${item.ply}`}
        item={item}
        playerId={playerId}
        engineCheck={queue.engine_check}
        engineNote={queue.engine_note}
        announce={announce}
        onNext={advance}
        onSkip={advance}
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

const STATUS_LABEL: Record<string, string> = {
  new: 'New position',
  again: 'Missed last time',
  review: 'Review: right last time',
}

function Puzzle({
  item,
  statusLabel,
  playerId,
  engineCheck,
  engineNote,
  announce,
  onNext,
  onSkip,
  onRecord,
  skipBusy = false,
  skipTitle = 'Go to the next position without recording anything',
  skipLabel = 'Skip',
  nextLabel = 'Next',
}: {
  item: PracticeItem
  /** Overrides the line under "White to move" (default: from the item's status). */
  statusLabel?: string
  playerId: string
  engineCheck: boolean
  engineNote: string | null
  announce: (text: string) => void
  onNext: () => void
  /** Skip while solving, after `tries` wrong moves. */
  onSkip: (tries: number, hintUsed: boolean) => void
  /** Stores the finished attempt (default: a free-practice attempt). */
  onRecord?: (attempt: PracticeAttemptInput) => Promise<unknown>
  skipBusy?: boolean
  skipTitle?: string
  skipLabel?: string
  nextLabel?: string
}) {
  const queryClient = useQueryClient()
  const from = useFromHere()

  const [status, setStatus] = useState<Status>('solving')
  // Moves played so far (every one before the end was wrong).
  const [tries, setTries] = useState(0)
  const [hintUsed, setHintUsed] = useState(false)
  // The move being checked, shown on the board meanwhile.
  const [pending, setPending] = useState<{ fen: string; from: string; to: string } | null>(null)
  const [feedback, setFeedback] = useState<{ tone: Tone; text: string } | null>(null)
  const [lastCheck, setLastCheck] = useState<PracticeCheck | null>(null)
  const [checkError, setCheckError] = useState<unknown>(null)
  const [selected, setSelected] = useState<string | null>(null)
  const [typed, setTyped] = useState('')
  const [typedError, setTypedError] = useState<string | null>(null)
  // After the end: how many moves of the engine's line are on the board.
  const [lineIndex, setLineIndex] = useState(0)
  const [record, setRecord] = useState<{ attempt: PracticeAttemptInput; error: unknown } | null>(null)
  const recorded = useRef(false)

  const done = status === 'solved' || status === 'revealed'
  const line = useMemo(() => buildLine(item.fen, item.best.line_san), [item.fen, item.best.line_san])
  const sideToMove = item.user_color === 'white' ? 'White' : 'Black'

  const say = (tone: Tone, text: string, spoken = text) => {
    setFeedback({ tone, text })
    announce(spoken)
  }

  const sendRecord = (attempt: PracticeAttemptInput) => {
    setRecord({ attempt, error: null })
    const save = onRecord ?? ((a: PracticeAttemptInput) => recordPracticeAttempt(playerId, a))
    save(attempt)
      .then(() => queryClient.invalidateQueries({ queryKey: ['practiceProgress', playerId] }))
      .catch((error: unknown) => setRecord({ attempt, error }))
  }

  // The puzzle is over: show the answer on the board and store the attempt
  // (once). The board goes back to the puzzle position, with the best move,
  // your move in the game and your own answer marked (see the legend); the
  // buttons under it play the engine's line from there.
  const end = (outcome: 'solved' | 'revealed', movesPlayed: number, hint: boolean, check: PracticeCheck | null) => {
    setStatus(outcome)
    setPending(null)
    setSelected(null)
    setLineIndex(0)
    setTypedError(null)
    if (outcome === 'solved' && check) {
      const text = check.verdict === 'mate'
        ? `Correct: ${check.move_san} is mate.`
        : check.verdict === 'alternative'
          ? `Correct: ${check.move_san} works too. The stored best move was ${item.best.san}.`
          : `Correct: ${check.move_san} is the best move.`
      say('good', text)
    } else {
      const text = `Solution: ${item.best.san}.`
      say('info', movesPlayed >= 3 ? `Not the move. ${text}` : text)
    }
    if (recorded.current) return
    recorded.current = true
    sendRecord({
      game_id: item.game_id,
      ply: item.ply,
      correct: outcome === 'solved' && movesPlayed === 1,
      tries: movesPlayed,
      solved: outcome === 'solved',
      hint_used: hint,
    })
  }

  const submit = async (move: Move) => {
    const n = tries + 1
    setStatus('checking')
    setPending({ fen: move.after, from: move.from, to: move.to })
    setSelected(null)
    setCheckError(null)
    setTypedError(null)
    let res: PracticeCheck
    try {
      res = await checkPracticeMove(item.game_id, item.ply, move.lan)
    } catch (error) {
      // Not counted as a try: the move was never judged.
      setCheckError(error)
      setPending(null)
      setStatus('solving')
      return
    }
    setTries(n)
    setLastCheck(res)
    if (res.correct) {
      end('solved', n, hintUsed, res)
      return
    }
    if (n >= 3) {
      end('revealed', n, true, res)
      return
    }
    setPending(null)
    setStatus('solving')
    if (n === 1) {
      say('bad', `${res.move_san}: not the move — try again.`, `${res.move_san} is not the move. Try again.`)
    } else {
      setHintUsed(true)
      say('bad', `${res.move_san}: not the move. Hint: move your ${item.best.piece}.`,
        `${res.move_san} is not the move. Hint: move your ${item.best.piece}.`)
    }
  }

  const tryMove = (fromSq: string, toSq: string): boolean => {
    if (status !== 'solving') return false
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
    if (status !== 'solving') return
    if (selected && selected !== square) {
      if (tryMove(selected, square)) return
    }
    setSelected(piece && square !== selected ? square : null)
  }

  const onTypedSubmit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault()
    if (status !== 'solving') return
    if (!typed.trim()) {
      setTypedError('Type a move first, for example Nf3 or g1f3.')
      return
    }
    const move = parseTypedMove(item.fen, typed)
    if (!move) {
      setTypedError(`"${typed.trim()}" is not a legal move here.`)
      return
    }
    setTyped('')
    void submit(move)
  }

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
  if (status === 'solving' && selected) {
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
  const engineLine = !done && tries === 0
    ? (!engineCheck && engineNote ? engineNote : null)
    : (lastCheck && !lastCheck.correct ? lastCheck.engine_note : null)

  return (
    <div className="grid grid-cols-1 md:grid-cols-[minmax(0,520px)_minmax(0,1fr)] gap-4 items-start">
      <div>
        <div className="w-full max-w-[520px] aspect-square">
          <Chessboard options={{
            position: boardFen,
            boardOrientation: item.user_color,
            allowDragging: status === 'solving',
            onPieceDrop,
            onSquareClick,
            squareStyles,
            arrows,
          }} />
        </div>
        {done && line.length > 0 && (
          <div className="flex items-center justify-center gap-2 mt-2 max-w-[520px]">
            <button
              type="button"
              onClick={() => setLineIndex((i) => Math.max(0, i - 1))}
              disabled={lineIndex === 0}
              aria-label="Previous move of the line"
              title="Previous move of the line"
              className={BUTTON}
              style={BUTTON_STYLE}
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
              style={BUTTON_STYLE}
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
        <div>
          <p className="font-semibold" style={{ color: 'var(--text-primary)' }}>
            {sideToMove} to move
          </p>
          <p className="text-xs" style={{ color: 'var(--text-muted)' }}>
            {statusLabel ?? STATUS_LABEL[item.status] ?? item.status}
            {item.attempts > 0 && ` · practised ${item.attempts} time${item.attempts === 1 ? '' : 's'}`}
          </p>
        </div>

        {!done && (
          <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>
            {item.last_move
              ? <>Your opponent played <span className="font-mono">{moveText(item.ply - 1, item.last_move.san)}</span>. </>
              : null}
            In the game you went wrong here. Find the best move.
          </p>
        )}

        {engineLine && (
          <p className="text-xs" style={{ color: 'var(--text-muted)' }}>{engineLine}</p>
        )}

        {feedback && (
          <p className="text-sm font-semibold" style={{ color: TONE_COLOR[feedback.tone] }}>
            {feedback.text}
          </p>
        )}

        {!done && (
          <>
            {status === 'checking' && (
              <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>Checking your move…</p>
            )}
            {checkError != null && (
              <div className="-mx-3 -mb-3">
                <QueryError compact message="Couldn't check that move. Try it again." error={checkError} />
              </div>
            )}
            <form onSubmit={onTypedSubmit} noValidate>
              <label htmlFor="practice-move" className="block text-xs mb-1" style={{ color: 'var(--text-secondary)' }}>
                Your move (SAN or UCI)
              </label>
              <div className="flex gap-2">
                <input
                  id="practice-move"
                  value={typed}
                  onChange={(e) => { setTyped(e.target.value); setTypedError(null) }}
                  // Read-only, not disabled, while a move is checked: a
                  // disabled field would drop the keyboard focus.
                  readOnly={status !== 'solving'}
                  aria-busy={status === 'checking' ? true : undefined}
                  autoComplete="off"
                  spellCheck={false}
                  placeholder="e.g. Nf3 or g1f3"
                  aria-invalid={typedError ? true : undefined}
                  aria-describedby={typedError ? 'practice-move-error' : undefined}
                  className={`flex-1 min-w-0 px-3 py-1.5 text-sm rounded-md border font-mono ${FOCUS}`}
                  style={{ background: 'var(--bg-primary)', borderColor: 'var(--border)', color: 'var(--text-primary)' }}
                />
                <button type="submit" disabled={status !== 'solving'} className={BUTTON} style={BUTTON_STYLE}>
                  Play
                </button>
              </div>
              {typedError && (
                <p id="practice-move-error" className="text-xs mt-1" style={{ color: 'var(--text-danger)' }}>
                  {typedError}
                </p>
              )}
            </form>
            <div className="flex gap-2 flex-wrap">
              <button
                type="button"
                onClick={() => end('revealed', tries, hintUsed, null)}
                disabled={status !== 'solving' || skipBusy}
                className={BUTTON}
                style={BUTTON_STYLE}
                title="Gives up on this position: it counts as not solved"
              >
                Show solution
              </button>
              <button
                type="button"
                onClick={() => onSkip(tries, hintUsed)}
                disabled={status !== 'solving' || skipBusy}
                className={BUTTON}
                style={BUTTON_STYLE}
                title={skipTitle}
              >
                {skipBusy ? 'Skipping…' : skipLabel}
              </button>
            </div>
            <p className="text-xs" style={{ color: 'var(--text-muted)' }}>
              Drag a piece, or click it and then its target square. Three tries;
              after the second you get a hint.
            </p>
          </>
        )}

        {done && (
          <AfterPuzzle
            item={item}
            line={line}
            lineIndex={lineIndex}
            onJump={setLineIndex}
            check={status === 'solved' ? lastCheck : null}
            from={from}
          />
        )}

        {done && record?.error != null && (
          <div className="-mx-3">
            <QueryError
              compact
              message="Couldn't save this attempt."
              error={record.error}
              onRetry={() => sendRecord(record.attempt)}
            />
          </div>
        )}

        {done && (
          <button type="button" onClick={onNext} autoFocus className={PRIMARY} style={PRIMARY_STYLE}>
            {nextLabel}
          </button>
        )}
      </div>
    </div>
  )
}

// The key under the board once a puzzle is over. Every entry names its move
// in words, so it reads without telling the colours apart.
function BoardLegend({ children }: { children: ReactNode }) {
  return (
    <ul className="mt-2 max-w-[520px] space-y-1 text-xs" style={{ color: 'var(--text-secondary)' }}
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
// what you played in the game, the motifs and where it happened.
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
              {motifLabel(m)}
            </span>
          ))}
        </div>
      )}

      <p className="text-xs" style={{ color: 'var(--text-muted)' }}>
        {item.opening_name ?? 'Unknown opening'}{item.eco ? ` (${item.eco})` : ''}
        {' · '}vs {item.opponent}{item.opponent_rating != null ? ` (${item.opponent_rating})` : ''}
        {' · '}{formatDate(item.played_at)}
        {' · '}{item.time_class}
        {item.phase ? ` · ${PHASE_LABEL[item.phase] ?? item.phase}` : ''}
      </p>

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

function ProgressPanel({ playerId, queue }: { playerId: string; queue: PracticeQueue | undefined }) {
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
        <p style={{ color: 'var(--text-muted)' }}>Loading...</p>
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
            rows={p.by_motif.map((r) => ({ key: r.motif, label: motifLabel(r.motif), color: motifColor(r.motif), t: r }))}
          />
          <TallyList
            title="By phase"
            rows={p.by_phase.map((r) => ({ key: r.phase, label: PHASE_LABEL[r.phase] ?? r.phase, t: r }))}
          />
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

function TallyList({
  title,
  rows,
}: {
  title: string
  rows: { key: string; label: string; color?: string; t: PracticeTally }[]
}) {
  if (rows.length === 0) return null
  return (
    <div>
      <p className="text-xs uppercase tracking-wide mb-1" style={{ color: 'var(--text-muted)' }}>{title}</p>
      <ul className="space-y-0.5">
        {rows.map((r) => (
          <li key={r.key} className="flex justify-between gap-2">
            <span className="truncate" style={{ color: r.color ?? 'var(--text-primary)' }}>{r.label}</span>
            <span className="whitespace-nowrap" style={{ color: 'var(--text-secondary)' }}>
              {r.t.attempts} attempt{r.t.attempts === 1 ? '' : 's'}
              <b className="ml-2 inline-block w-10 text-right" style={{ color: 'var(--text-primary)' }}>
                {shareText(r.t.share)}
              </b>
            </span>
          </li>
        ))}
      </ul>
    </div>
  )
}
