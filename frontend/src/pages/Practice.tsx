import { useMemo, useRef, useState, type CSSProperties, type FormEvent } from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Chessboard } from 'react-chessboard'
import type { PieceDropHandlerArgs, SquareHandlerArgs } from 'react-chessboard'
import { Chess } from 'chess.js'
import type { Move, Square } from 'chess.js'
import {
  checkPracticeMove, getPractice, getPracticeProgress, recordPracticeAttempt,
  type PracticeAttemptInput, type PracticeCheck, type PracticeItem, type PracticeQueue,
  type PracticeTally,
} from '../api/client'
import BackButton from '../components/BackButton'
import RangeTempoFilters from '../components/RangeTempoFilters'
import SegmentedControl from '../components/SegmentedControl'
import QueryError from '../components/QueryError'
import AnalysisEmpty from '../components/AnalysisEmpty'
import ClassificationBadge from '../components/ClassificationBadge'
import { useTimeRange } from '../lib/useTimeRange'
import { useTimeClass } from '../lib/useTimeClass'
import { beforeMove, gameHref, useFromHere } from '../lib/gameLinks'
import { MOTIFS, isMotif, motifLabel } from '../lib/motifs'
import { motifColor, tint } from '../lib/palette'
import { formatDate, formatUserEval } from '../lib/format'

// Practice: your own errors as puzzles. The rules (which positions, the
// repetition schedule, when a move counts as right) are in the backend's
// analytics/practice.py.
//
// Structure: Practice (URL filters, the queue and progress queries) ->
// PracticeSession (one fetched batch, walked through with an index; keyed on
// the filters and a batch counter, so a background refetch of the queue
// never swaps the puzzle you are solving) -> Puzzle (one position; keyed on
// game and ply, so its state starts fresh for every position).

const PHASES = ['opening', 'middlegame', 'endgame'] as const
type Phase = (typeof PHASES)[number]
const PHASE_LABEL: Record<string, string> = {
  opening: 'Opening',
  middlegame: 'Middlegame',
  endgame: 'Endgame',
}

const BATCH_SIZE = 10

// The best move's arrow (hex: it ends up in an SVG attribute; same green as
// the game review's first engine arrow).
const BEST_ARROW_COLOR = '#22c55e'
// Board tints, as in the game review.
const LAST_MOVE_TINT = 'rgba(234, 179, 8, 0.22)'
const SELECTED_TINT = 'rgba(129, 140, 248, 0.45)'
const TARGET_RING = 'inset 0 0 0 4px rgba(129, 140, 248, 0.55)'
const TARGET_DOT = 'radial-gradient(circle, rgba(129,140,248,0.55) 20%, transparent 22%)'

// cp_loss at or beyond this is a mate or tablebase score, not pawns.
const MATE_SCALE_CP = 5000

const FOCUS =
  'focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--focus-ring)]'
const BUTTON = `px-3 py-1.5 rounded border text-sm transition-colors hover:border-indigo-500 disabled:opacity-50 disabled:hover:border-[var(--border)] ${FOCUS}`
const BUTTON_STYLE = { borderColor: 'var(--border)', color: 'var(--text-secondary)', background: 'var(--bg-card)' }
const PRIMARY = `px-4 py-1.5 rounded text-sm font-semibold transition-opacity hover:opacity-90 ${FOCUS}`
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

/** When the next position comes up: "in 8 minutes (5 Dec 2026, 14:32)".
 * `now` is when the queue was fetched (the counts are from then too). */
function dueText(iso: string, now: number): string {
  const due = new Date(iso)
  const minutes = Math.round((due.getTime() - now) / 60_000)
  const rtf = new Intl.RelativeTimeFormat('en', { numeric: 'auto' })
  let rel: string
  if (minutes < 1) rel = 'any moment now'
  else if (minutes < 60) rel = rtf.format(minutes, 'minute')
  else if (minutes < 48 * 60) rel = rtf.format(Math.round(minutes / 60), 'hour')
  else rel = rtf.format(Math.round(minutes / 1440), 'day')
  const abs = due.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
  return `${rel} (${abs})`
}

/** A move on the board, auto-queening a pawn that reaches the last rank
 * unless `promo` names the piece; null when it is not legal. */
function makeMove(fen: string, from: string, to: string, promo?: string): Move | null {
  try {
    const c = new Chess(fen)
    let promotion = promo
    if (!promotion) {
      const piece = c.get(from as Square)
      if (piece?.type === 'p' && (to.endsWith('8') || to.endsWith('1'))) promotion = 'q'
    }
    return c.move({ from, to, promotion })
  } catch {
    return null
  }
}

/** A typed move, in SAN ("Nf3", "exd5", "O-O", "e8=Q") or UCI ("g1f3",
 * "e7e8q"); null when it can't be read or is not legal. */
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
    enabled: !!id,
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

      {/* The one live region of the page: results of a move are announced here. */}
      <div role="status" aria-live="polite" className="sr-only">{announcement}</div>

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
    </div>
  )
}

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
                ? ` The next one comes up ${dueText(queue.next_due_at, fetchedAt)}.`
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
      />
    </div>
  )
}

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
  playerId,
  engineCheck,
  engineNote,
  announce,
  onNext,
}: {
  item: PracticeItem
  playerId: string
  engineCheck: boolean
  engineNote: string | null
  announce: (text: string) => void
  onNext: () => void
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
    recordPracticeAttempt(playerId, attempt)
      .then(() => queryClient.invalidateQueries({ queryKey: ['practiceProgress', playerId] }))
      .catch((error: unknown) => setRecord({ attempt, error }))
  }

  // The puzzle is over: show the line and store the attempt (once).
  const end = (outcome: 'solved' | 'revealed', movesPlayed: number, hint: boolean, check: PracticeCheck | null) => {
    setStatus(outcome)
    setPending(null)
    setSelected(null)
    // Found the stored best move: leave it on the board (the line's first
    // move); otherwise start the line from the puzzle position.
    setLineIndex(outcome === 'solved' && check?.move_uci === item.best.uci && line.length > 0 ? 1 : 0)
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
  const boardFen = done
    ? (lineIndex === 0 ? item.fen : line[lineIndex - 1].fen)
    : (pending?.fen ?? item.fen)

  const squareStyles: Record<string, CSSProperties> = {}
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
  if (lastFrom) squareStyles[lastFrom] = { background: LAST_MOVE_TINT }
  if (lastTo) squareStyles[lastTo] = { background: LAST_MOVE_TINT }
  if (!done && hintUsed) {
    squareStyles[item.best.from_square] = {
      background: 'color-mix(in srgb, var(--warning) 50%, transparent)',
    }
  }
  if (status === 'solving' && selected) {
    squareStyles[selected] = { background: SELECTED_TINT }
    try {
      const c = new Chess(item.fen)
      for (const m of c.moves({ square: selected as Square, verbose: true })) {
        squareStyles[m.to] = c.get(m.to as Square) ? { boxShadow: TARGET_RING } : { background: TARGET_DOT }
      }
    } catch {
      // ignore an impossible selection
    }
  }
  if (status === 'solved' && lineIndex === 0 && lastCheck) {
    const to = lastCheck.move_uci.slice(2, 4)
    squareStyles[to] = { background: 'color-mix(in srgb, var(--success) 45%, transparent)' }
  }
  // After the end, the next move of the engine's line as an arrow (the best
  // move on the starting position).
  const nextStep = done ? line[lineIndex] : undefined
  const arrows = nextStep
    ? [{ startSquare: nextStep.from, endSquare: nextStep.to, color: BEST_ARROW_COLOR }]
    : []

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
      </div>

      <div className="rounded-lg border p-4 space-y-3" style={CARD_STYLE}>
        <div>
          <p className="font-semibold" style={{ color: 'var(--text-primary)' }}>
            {sideToMove} to move
          </p>
          <p className="text-xs" style={{ color: 'var(--text-muted)' }}>
            {STATUS_LABEL[item.status] ?? item.status}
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
                disabled={status !== 'solving'}
                className={BUTTON}
                style={BUTTON_STYLE}
                title="Gives up on this position: it counts as not solved"
              >
                Show solution
              </button>
              <button
                type="button"
                onClick={onNext}
                disabled={status !== 'solving'}
                className={BUTTON}
                style={BUTTON_STYLE}
                title="Go to the next position without recording anything"
              >
                Skip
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
            Next
          </button>
        )}
      </div>
    </div>
  )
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
