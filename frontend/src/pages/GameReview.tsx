import { useState, useMemo, useEffect, useCallback, useRef } from 'react'
import { useParams, useLocation, useNavigate, useSearchParams, Link } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Chessboard } from 'react-chessboard'
import type { PieceDropHandlerArgs, SquareHandlerArgs } from 'react-chessboard'
import { Chess } from 'chess.js'
import type { Square } from 'chess.js'
import {
  AreaChart, Area, XAxis, YAxis, Tooltip, ResponsiveContainer, ReferenceLine,
  ReferenceArea, ReferenceDot,
} from 'recharts'
import {
  analyzePosition, getAnnotatedPgn, getGame, isApiError, saveAnnotatedPgn, updateGame,
  GAME_NOTES_MAX_CHARS, type AnalyzeLine, type GameDetail, type GameMove,
} from '../api/client'
import { copyText } from '../lib/clipboard'
import { uciMove } from '../lib/chessMoves'
import { ERROR_CLASSES, beforeMove, isUserError, parsePlyTarget, resolvePly } from '../lib/gameLinks'
import InfoTip from '../components/InfoTip'
import QueryError from '../components/QueryError'
import ResultBadge from '../components/ResultBadge'
import SourceLink from '../components/SourceLink'
import ClassificationBadge from '../components/ClassificationBadge'
import ClassificationIcon from '../components/ClassificationIcon'
import { CLASS_DESCRIPTIONS, CLASS_ORDER } from '../lib/classification'
import { boardColor, classChartColor, classColor, type BoardColor } from '../lib/palette'
import { resultPhrase, formatDate, formatMoveLoss } from '../lib/format'
import { usePageWidth } from '../lib/pageWidth'
import { BackIcon } from '../lib/icons'
import {
  BoardSkeleton, ChartAreaSkeleton, LoadingRegion, Skeleton, SkeletonCard, SkeletonText,
} from '../components/Skeleton'

const PHASE_COLORS: Record<string, string> = {
  opening: '#3b82f6',
  middlegame: '#a855f7',
  endgame: '#22c55e',
}

const START_FEN = 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1'

// Arrows for the engine's top moves. Rank 1 is green (the move), 2/3 are
// indigo shades that read as weaker alternatives (the same green as the best
// move on the Practice board). The colours are the --board-arrow-* variables
// in index.css; see boardColor() for why they are read as literal values.
const ENGINE_ARROWS: BoardColor[] = ['arrow-best', 'arrow-alt', 'arrow-alt2']
const engineArrowColor = (rank: number) => boardColor(ENGINE_ARROWS[Math.min(rank, ENGINE_ARROWS.length - 1)])

const ENGINE_PREF_KEY = 'chess_review_engine_on'

// Fixed sizes around the board (px), used to compute the board's size.
// Eval bar (22) + gap-1 (4) to the left of the board.
const EVAL_COL = 26
// gap-4 between the board column and the right column.
const GRID_GAP = 16
// Under the board: nav buttons (28 + mt-1 4) + eval graph (80 + mt-1 4).
const BELOW_BOARD = 116
// The right column beside the board from lg on: wider on large screens.
// The media queries match Tailwind's lg (64rem), 2xl (96rem) and the custom
// 3xl (120rem) breakpoints.
function rightColumnWidth(): number {
  if (window.matchMedia('(min-width: 120rem)').matches) return 420
  if (window.matchMedia('(min-width: 96rem)').matches) return 380
  return 340
}
// Below lg the columns are stacked and the board takes the column's width,
// but at most this share of the window height.
const STACKED_MAX_HEIGHT = 0.7

// The page's layout, shared by the page and its loading placeholders.
// The page fits the window from lg: viewport - nav - main's padding.
const PAGE_FRAME = 'lg:h-[calc(100vh-100px)] flex flex-col'
// From lg on the top bar and the status line are capped to the width of
// board column + gap + right column (--top-bar-w), so their right edge lands
// on the move list's right edge; from 2xl on everything is centred.
const CAPPED = 'lg:max-w-[var(--top-bar-w)] 2xl:w-full 2xl:mx-auto'
const META_BAR = 'bg-card border border-gray-700 rounded-lg px-3 py-1.5 mb-2 flex items-center gap-x-3 text-sm'
const BOARD_GRID = 'grid grid-cols-1 lg:grid-cols-[var(--board-col)_var(--right-col)] gap-4 lg:flex-1 lg:min-h-0 lg:grid-rows-1 2xl:justify-center'
const BOARD_ROW = 'flex gap-1 justify-center lg:justify-start'
const RIGHT_PANEL = 'flex flex-col gap-2 min-h-0'
// The move list takes what the cards above it leave. From lg it keeps at
// least 10rem: in a low window the page then scrolls a little, instead of the
// list closing up to nothing.
const MOVE_LIST_SIZE = 'flex-1 min-h-0 max-h-[60vh] lg:max-h-none lg:min-h-40'
// The cards of the right column, and the room of the live engine's three
// lines (3 x 28 + 2 x 2 px): kept while the engine is on and thinking, so the
// cards and the move list under it stay in place when the user steps through
// the game.
const PANEL_CARD = 'bg-card border border-gray-700 rounded-lg px-3 py-2'
const ENGINE_LINES_SIZE = 'min-h-[88px]'
// The classification summary: three columns of "icon, count, name".
const CLASS_GRID = 'grid grid-cols-3 gap-x-2 gap-y-1 text-xs'

function topBarWidth(boardSize: number, rightCol: number): string {
  return boardSize > 0 ? `${boardSize + EVAL_COL + GRID_GAP + rightCol}px` : 'none'
}

function gridColumns(boardSize: number, rightCol: number): React.CSSProperties {
  return {
    '--board-col': boardSize > 0 ? `${boardSize + EVAL_COL}px` : '1fr',
    '--right-col': `${rightCol}px`,
  } as React.CSSProperties
}

/**
 * The game page while the game loads: the top bar, the board's square at
 * the size the board will have (the grid is the page's own, measured through
 * `gridRef`), the buttons and the eval graph under it, and the right column's
 * cards. Nothing moves when the game comes.
 */
function GameReviewSkeleton({ gridRef, boardSize, rightCol, engineOn }: {
  gridRef: (el: HTMLDivElement | null) => void
  boardSize: number
  rightCol: number
  engineOn: boolean
}) {
  return (
    <LoadingRegion
      label="Loading..."
      className={PAGE_FRAME}
      style={{ '--top-bar-w': topBarWidth(boardSize, rightCol) } as React.CSSProperties}
    >
      {/* As high as the real bar: the opening, tempo and date take two lines
          below 2xl (one from 2xl), the result pill and the buttons are 23 px.
          The board's size on lg follows the height left under it. */}
      <div aria-hidden className={`${META_BAR} flex-wrap gap-y-1 ${CAPPED}`}>
        <SkeletonText className="w-12 shrink-0" />
        <div className="flex flex-col gap-y-0.5 flex-[1_1_16rem] min-w-0">
          <SkeletonText className="w-80 max-w-full" />
          <SkeletonText className="leading-[23px] w-44 2xl:hidden" />
        </div>
        <Skeleton className="h-[23px] w-full lg:w-[32rem] max-w-full" />
      </div>
      <div ref={gridRef} className={BOARD_GRID} style={gridColumns(boardSize, rightCol)}>
        <div className="flex flex-col min-h-0">
          <div className={BOARD_ROW} style={boardSize > 0 ? { height: boardSize } : undefined}>
            <Skeleton className="w-[22px] shrink-0 rounded-sm" />
            {boardSize > 0 && <BoardSkeleton className="shrink-0" style={{ width: boardSize, height: boardSize }} />}
          </div>
          <div className="flex items-center justify-center gap-1.5 mt-1 h-7">
            {[0, 1, 2, 3, 4, 5, 6].map((i) => <Skeleton key={i} className={i === 3 ? 'h-4 w-16' : 'size-7'} />)}
          </div>
          <ChartAreaSkeleton
            className="mt-1 mx-auto max-w-full"
            style={{ height: 80, width: boardSize > 0 ? boardSize + EVAL_COL : '100%' }}
          />
        </div>
        <div className={RIGHT_PANEL}>
          {[0, 1].map((i) => (
            <SkeletonCard key={i} className="rounded px-3 py-2 flex items-center gap-2">
              <Skeleton className="size-3.5 rounded-sm" />
              <SkeletonText className="w-40" />
            </SkeletonCard>
          ))}
          {/* The analysis card, the accuracy and classifications, and the
              empty note. */}
          <SkeletonCard className="px-3 py-2">
            <SkeletonText className="text-xs leading-5 w-28" />
            <div className={`mt-1 ${engineOn ? ENGINE_LINES_SIZE : ''}`}>
              {(engineOn ? ['w-52', 'w-60', 'w-56'] : ['w-60']).map((w) => (
                <SkeletonText key={w} className={`text-sm leading-7 ${w}`} />
              ))}
            </div>
            <SkeletonText className="text-xs mt-1 w-44" />
          </SkeletonCard>
          <SkeletonCard className="px-3 py-2">
            <div className="flex items-center justify-between">
              <SkeletonText className="text-2xl w-40" />
              <SkeletonText className="text-xs w-20" />
            </div>
            <SkeletonText className="text-[11px] leading-6 mt-1 mb-1 w-36" />
            <div className={CLASS_GRID}>
              {[0, 1, 2, 3, 4, 5].map((i) => <SkeletonText key={i} className="leading-5 w-20" />)}
            </div>
          </SkeletonCard>
          <SkeletonCard className="px-3 py-1.5">
            <Skeleton className="h-7 w-full" />
          </SkeletonCard>
          <SkeletonCard className={`p-3 ${MOVE_LIST_SIZE} min-h-40`}>
            <div className="space-y-2">
              {[0, 1, 2, 3, 4, 5].map((i) => <SkeletonText key={i} className="text-sm w-3/4" />)}
            </div>
          </SkeletonCard>
        </div>
      </div>
    </LoadingRegion>
  )
}

/** A board FEN from a stored fen_key (which has no move counters). */
function boardFen(key: string): string {
  return key.split(' ').length === 4 ? `${key} 0 1` : key
}

/** "12. Nf3 Nc6 13. Bb5" for a line that starts with the move at `ply`. */
function numberedLine(sans: string[], ply: number): string {
  return sans
    .map((san, i) => {
      const p = ply + i
      const white = p % 2 === 1
      const num = Math.ceil(p / 2)
      if (white) return `${num}. ${san}`
      return i === 0 ? `${num}... ${san}` : san
    })
    .join(' ')
}

// An exploration line branching off the mainline at `fromPly`. `cursor` is how
// many of its moves are currently shown (0 = the branch-point position itself).
interface VariationMove {
  san: string
  uci: string
  fen: string
  from: string
  to: string
}
interface Variation {
  fromPly: number
  moves: VariationMove[]
  cursor: number
}

export default function GameReview() {
  usePageWidth('wide')
  const { id } = useParams<{ id: string }>()
  const location = useLocation()
  const navigate = useNavigate()
  const [searchParams] = useSearchParams()
  // Deep-link: ?ply=N opens on that ply (e.g. the position right before a
  // missed move); ?ply=first-error / ?ply=opening are resolved once the game
  // has loaded (lib/gameLinks.ts). Until the user moves, the board follows
  // that target; afterwards it shows what they picked.
  const plyTarget = parsePlyTarget(searchParams.get('ply'))
  const [chosenPly, setChosenPly] = useState<number | null>(
    typeof plyTarget === 'number' ? plyTarget : null,
  )
  const [copied, setCopied] = useState<'idle' | 'done' | 'failed'>('idle')
  const [copiedAnnotated, setCopiedAnnotated] = useState<'idle' | 'done' | 'failed'>('idle')
  // Where "Save annotated PGN" put the file (or why it failed); stays until
  // the next save so the path can be read and selected.
  const [saved, setSaved] = useState<{ ok: boolean; text: string } | null>(null)
  // Hover cursor on the eval chart. We track this ourselves (rounded to the
  // nearest real ply) instead of letting Recharts' Tooltip draw one, because
  // its default cursor snaps to the nearest data point — which now includes
  // synthetic zero-crossing rows at fractional plys, producing a second
  // vertical line whenever the user hovered over a sign flip.
  const [hoverPly, setHoverPly] = useState<number | null>(null)

  // Interactive exploration: a side variation the user plays out by dragging
  // (or clicking) pieces, branching from whatever position is on the board.
  const [variation, setVariation] = useState<Variation | null>(null)
  // Click-to-move: the currently selected source square (null = nothing held).
  const [selectedSquare, setSelectedSquare] = useState<string | null>(null)

  // Live engine on/off, persisted. When on, every position the user lands on
  // (mainline or variation) is sent to Stockfish for top-N moves + eval.
  const [engineOn, setEngineOn] = useState<boolean>(() => {
    try { return localStorage.getItem(ENGINE_PREF_KEY) !== 'false' } catch { return true }
  })
  useEffect(() => {
    try { localStorage.setItem(ENGINE_PREF_KEY, engineOn ? 'true' : 'false') } catch { /* ignore */ }
  }, [engineOn])

  // Back goes to where the user came from (the page passes its path with
  // its selection as state.from). Without one, step back in the history if
  // there is any, else to the player's game list.
  const backFrom: string | undefined = location.state?.from
  const hasHistory = typeof window !== 'undefined' && (window.history.state?.idx ?? 0) > 0

  const query = useQuery({
    queryKey: ['game', id],
    queryFn: () => getGame(id!),
    enabled: !!id,
  })

  const queryClient = useQueryClient()
  // The bookmark (star): shown at once, rolled back if the save fails. The
  // game lists show the star, so they are refreshed afterwards.
  const bookmarkMutation = useMutation({
    mutationFn: (next: boolean) => updateGame(id!, { is_bookmarked: next }),
    onMutate: (next: boolean) => {
      const prev = queryClient.getQueryData<GameDetail>(['game', id])
      if (prev) queryClient.setQueryData<GameDetail>(['game', id], { ...prev, is_bookmarked: next })
      return { prev }
    },
    onError: (_e, _next, ctx) => {
      if (ctx?.prev) queryClient.setQueryData(['game', id], ctx.prev)
    },
    onSuccess: (data) => {
      const prev = queryClient.getQueryData<GameDetail>(['game', id])
      if (prev) queryClient.setQueryData<GameDetail>(['game', id], { ...prev, is_bookmarked: data.is_bookmarked })
      if (prev) queryClient.invalidateQueries({ queryKey: ['games', prev.player_id] })
    },
  })
  const saveMutation = useMutation({
    mutationFn: () => saveAnnotatedPgn(id!),
    onSuccess: (file) => setSaved({ ok: true, text: `Saved to ${file.path}` }),
    onError: (e) => setSaved({ ok: false, text: `Could not save the file: ${e instanceof Error ? e.message : 'unknown error'}` }),
  })

  const game = query.data
  const moveCount = game?.moves.length ?? 0
  const currentPly = Math.min(
    chosenPly ?? (game ? resolvePly(plyTarget, game.moves) : 0),
    moveCount,
  )

  // Board positions straight from the API (fen_before of the first move,
  // then fen_after of every move), so nothing is replayed here and a game
  // that doesn't start from the initial position shows correctly. Always a
  // full FEN (never 'start'): it also seeds chess.js for the variation
  // explorer and is what the live engine analyses.
  const positions = useMemo(() => {
    if (!game || game.moves.length === 0) return [START_FEN]
    const out: string[] = []
    const first = game.moves[0].fen_before
    out.push(first ? boardFen(first) : START_FEN)
    for (const m of game.moves) {
      out.push(m.fen_after ? boardFen(m.fen_after) : out[out.length - 1])
    }
    return out
  }, [game])

  // FEN currently shown on the board: the variation tip (or its branch point)
  // when exploring, otherwise the mainline position at `currentPly`.
  const displayFen = useMemo<string | null>(() => {
    if (!game) return null
    if (variation) {
      return variation.cursor === 0
        ? positions[variation.fromPly] ?? null
        : variation.moves[variation.cursor - 1]?.fen ?? null
    }
    return positions[currentPly] ?? null
  }, [game, variation, currentPly, positions])

  // Who's to move at the displayed position (from the FEN; the ply parity
  // is the fallback).
  const fenSide = displayFen?.split(' ')[1]
  const whiteToMove = fenSide
    ? fenSide === 'w'
    : (variation ? variation.fromPly + variation.cursor : currentPly) % 2 === 0

  // Debounce the position fed to the engine so rapid arrow-stepping fires a
  // single request for the position you land on, not one per ply.
  const [debouncedFen, setDebouncedFen] = useState<string | null>(null)
  useEffect(() => {
    const t = setTimeout(() => setDebouncedFen(displayFen), 250)
    return () => clearTimeout(t)
  }, [displayFen])

  const engineQuery = useQuery({
    queryKey: ['analyze', debouncedFen],
    queryFn: ({ signal }) => analyzePosition(debouncedFen!, 3, 18, signal),
    enabled: engineOn && !!debouncedFen,
    staleTime: Infinity,   // a position's eval never changes
    gcTime: 5 * 60 * 1000,
    retry: false,
  })

  // Only trust engine output once the debounce has caught up to the displayed
  // position — otherwise we'd briefly paint the previous position's lines.
  const engineSettled = debouncedFen === displayFen
  const engineData = engineSettled ? engineQuery.data : undefined
  const engineReady = engineOn && !!engineData
  const engineError = engineOn && engineSettled && engineQuery.isError
    ? (engineQuery.error instanceof Error ? engineQuery.error.message : 'The engine did not answer.')
    : null
  const engineLoading = engineOn && !!displayFen && !engineReady && !engineError
  // During an import the backend runs the engine on reduced threads (still
  // usable, just shallower/slower); surface that as a subtle indicator.
  const engineReduced = engineReady && !!engineData?.reduced
  const engineLines: AnalyzeLine[] =
    engineReady && engineData && !engineData.game_over ? engineData.lines : []

  // Apply a move (from drag or click) to the displayed position, extending or
  // starting a variation. Returns false for illegal moves so the piece snaps
  // back. Auto-queens unless an explicit promotion piece is supplied.
  const tryMove = useCallback(
    (from: string, to: string, promo?: string): boolean => {
      if (!displayFen) return false
      let move
      try {
        const c = new Chess(displayFen)
        let promotion = promo
        if (!promotion) {
          const piece = c.get(from as Square)
          if (piece?.type === 'p' && (to.endsWith('8') || to.endsWith('1'))) promotion = 'q'
        }
        move = c.move({ from, to, promotion })
      } catch {
        return false
      }
      if (!move) return false
      const vm: VariationMove = {
        san: move.san,
        uci: move.lan,
        fen: move.after,
        from: move.from,
        to: move.to,
      }
      setVariation((prev) => {
        if (!prev) return { fromPly: currentPly, moves: [vm], cursor: 1 }
        const kept = prev.moves.slice(0, prev.cursor)
        return { fromPly: prev.fromPly, moves: [...kept, vm], cursor: prev.cursor + 1 }
      })
      setSelectedSquare(null)
      return true
    },
    [displayFen, currentPly],
  )

  const onPieceDrop = useCallback(
    ({ sourceSquare, targetSquare }: PieceDropHandlerArgs): boolean => {
      if (!targetSquare) return false
      return tryMove(sourceSquare, targetSquare)
    },
    [tryMove],
  )

  const onSquareClick = useCallback(
    ({ square, piece }: SquareHandlerArgs) => {
      if (selectedSquare && selectedSquare !== square) {
        if (tryMove(selectedSquare, square)) return
      }
      setSelectedSquare(piece && square !== selectedSquare ? square : null)
    },
    [selectedSquare, tryMove],
  )

  const playUci = useCallback(
    (uci: string) => {
      if (!uci || uci.length < 4) return
      tryMove(uci.slice(0, 2), uci.slice(2, 4), uci.length > 4 ? uci[4] : undefined)
    },
    [tryMove],
  )

  // Navigation. The buttons, the chart, the move list and the error jumps
  // (N/P) all return to the mainline; the arrow keys and ⟨ ⟩ walk the
  // variation when one is open, then fall through to the game.
  const goMainline = useCallback(
    (ply: number) => {
      setVariation(null)
      setSelectedSquare(null)
      setChosenPly(Math.max(0, Math.min(moveCount, ply)))
    },
    [moveCount],
  )

  const stepBack = useCallback(() => {
    setSelectedSquare(null)
    if (variation) {
      // Walk back through the line; at the branch point, drop the variation
      // and land on the mainline position we branched from.
      setVariation(variation.cursor > 0 ? { ...variation, cursor: variation.cursor - 1 } : null)
    } else {
      setChosenPly(Math.max(0, currentPly - 1))
    }
  }, [variation, currentPly])

  const stepForward = useCallback(() => {
    setSelectedSquare(null)
    if (variation) {
      if (variation.cursor < variation.moves.length) {
        setVariation({ ...variation, cursor: variation.cursor + 1 })
      }
    } else {
      setChosenPly(Math.min(moveCount, currentPly + 1))
    }
  }, [variation, currentPly, moveCount])

  const jumpVariation = useCallback((cursor: number) => {
    setSelectedSquare(null)
    setVariation((prev) => (prev ? { ...prev, cursor } : prev))
  }, [])

  // Your errors (inaccuracy and worse), as the position before each one.
  const errorPlies = useMemo(
    () => (game ? [...new Set(game.moves.filter(isUserError).map((m) => beforeMove(m.ply)))] : []),
    [game],
  )
  // Measured from the mainline position (the branch point while exploring).
  const nextError = errorPlies.find((p) => p > currentPly)
  const prevError = [...errorPlies].reverse().find((p) => p < currentPly)

  // Keyboard navigation: arrows walk the game (or the open variation),
  // Home/End jump to the start/end of the game, N/P to the next/previous
  // error of yours. The board itself has no shortcuts of its own.
  useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey || e.defaultPrevented) return
      // Keys typed into a form field belong to that field.
      const el = e.target as HTMLElement | null
      if (el && (
        el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.tagName === 'SELECT'
        || el.isContentEditable
      )) return
      let handled = true
      if (e.key === 'ArrowLeft') stepBack()
      else if (e.key === 'ArrowRight') stepForward()
      else if (e.key === 'Home') goMainline(0)
      else if (e.key === 'End') goMainline(moveCount)
      else if ((e.key === 'n' || e.key === 'N') && nextError !== undefined) goMainline(nextError)
      else if ((e.key === 'p' || e.key === 'P') && prevError !== undefined) goMainline(prevError)
      else handled = false
      // Home/End and the arrows would otherwise also scroll the page.
      if (handled) e.preventDefault()
    }
    window.addEventListener('keydown', handler)
    return () => window.removeEventListener('keydown', handler)
  }, [stepBack, stepForward, goMainline, moveCount, nextError, prevError])

  // The move that led to the displayed position: its squares are highlighted,
  // and a move of the game carries its classification icon (a variation has
  // no grades). Castling may be stored as the king taking its own rook
  // ("e1h1"); read on the position, its target is the king's own square.
  const lastMove = useMemo<{ from: string; to: string; classification: string | null } | null>(() => {
    if (!game) return null
    if (variation && variation.cursor > 0) {
      const vm = variation.moves[variation.cursor - 1]
      return { from: vm.from, to: vm.to, classification: null }
    }
    const ply = variation ? variation.fromPly : currentPly
    const move = ply > 0 ? game.moves[ply - 1] : undefined
    if (!move || move.uci.length < 4) return null
    return {
      from: move.uci.slice(0, 2),
      to: uciMove(positions[ply - 1], move.uci)?.to ?? move.uci.slice(2, 4),
      classification: variation ? null : move.classification,
    }
  }, [game, variation, currentPly, positions])

  // Last move + selection/legal-target highlights on the board.
  const squareStyles = useMemo<Record<string, React.CSSProperties>>(() => {
    const styles: Record<string, React.CSSProperties> = {}
    if (lastMove) {
      styles[lastMove.from] = { background: 'rgba(234, 179, 8, 0.22)' }
      styles[lastMove.to] = { background: 'rgba(234, 179, 8, 0.22)' }
    }
    // Selected piece + its legal destinations (click-to-move affordance).
    if (selectedSquare && displayFen) {
      styles[selectedSquare] = { background: 'rgba(129, 140, 248, 0.45)' }
      try {
        const c = new Chess(displayFen)
        for (const m of c.moves({ square: selectedSquare as Square, verbose: true })) {
          const occupied = !!c.get(m.to as Square)
          styles[m.to] = occupied
            ? { boxShadow: 'inset 0 0 0 4px rgba(129, 140, 248, 0.55)' }
            : { background: 'radial-gradient(circle, rgba(129,140,248,0.55) 20%, transparent 22%)' }
        }
      } catch { /* ignore illegal selection */ }
    }
    return styles
  }, [lastMove, selectedSquare, displayFen])

  const evalData = useMemo(() => {
    if (!game) return []
    // Build raw eval points, then walk pair-by-pair inserting a synthetic
    // zero-crossing whenever the eval flips sign. Each resulting point carries
    // three keys — eval (the real curve), evalWhite (clamped to >=0, fed to the
    // white fill area), evalBlack (clamped to <=0, fed to the dark fill area).
    // Because the synthetic point sits at exactly (ply, 0) in all three series,
    // both fill polygons close cleanly at the zero line where the curve crosses
    // it; no SVG gradient or clip-path tricks needed.
    const raw = game.moves.map((m, i) => ({
      ply: i + 1,
      eval: m.eval_after_cp != null
        ? Math.max(-5, Math.min(5, m.eval_after_cp / 100))
        : null,
    }))
    type Row = { ply: number; eval: number | null; evalWhite: number | null; evalBlack: number | null }
    const out: Row[] = []
    for (let i = 0; i < raw.length; i++) {
      const curr = raw[i]
      if (i > 0) {
        const prev = raw[i - 1]
        if (prev.eval != null && curr.eval != null &&
            ((prev.eval > 0 && curr.eval < 0) || (prev.eval < 0 && curr.eval > 0))) {
          const t = prev.eval / (prev.eval - curr.eval)
          const crossPly = prev.ply + t * (curr.ply - prev.ply)
          out.push({ ply: crossPly, eval: 0, evalWhite: 0, evalBlack: 0 })
        }
      }
      out.push({
        ply: curr.ply,
        eval: curr.eval,
        evalWhite: curr.eval != null ? Math.max(0, curr.eval) : null,
        evalBlack: curr.eval != null ? Math.min(0, curr.eval) : null,
      })
    }
    return out
  }, [game])

  // Phase bands for the chart background. Group consecutive plies sharing a
  // phase so each band is one <ReferenceArea> rather than per-ply slivers.
  // Then close the 1-ply gap between adjacent bands by extending each one to
  // the midpoint with its neighbor, so the colors meet 50/50 across the
  // transition instead of leaving a strip of bare background.
  const phaseBands = useMemo(() => {
    if (!game) return []
    const bands: { from: number; to: number; phase: string }[] = []
    let current: { from: number; to: number; phase: string } | null = null
    game.moves.forEach((m, i) => {
      const ply = i + 1
      if (!m.phase) return
      if (current && current.phase === m.phase) {
        current.to = ply
      } else {
        if (current) bands.push(current)
        current = { from: ply, to: ply, phase: m.phase }
      }
    })
    if (current) bands.push(current)
    for (let i = 0; i < bands.length - 1; i++) {
      const mid = (bands[i].to + bands[i + 1].from) / 2
      bands[i].to = mid
      bands[i + 1].from = mid
    }
    return bands
  }, [game])

  // User moves classified as a real error (or a "miss") get a colored dot on
  // the chart so the user can spot their critical moments at a glance.
  const errorDots = useMemo(() => {
    if (!game) return []
    return game.moves
      .map((m, i) => ({ m, ply: i + 1 }))
      .filter(({ m }) => isUserError(m))
      .map(({ m, ply }) => ({
        ply,
        eval: m.eval_after_cp != null ? Math.max(-5, Math.min(5, m.eval_after_cp / 100)) : 0,
        classification: m.classification as string,
      }))
  }, [game])

  const classCounts = useMemo(() => {
    if (!game) return {}
    const counts: Record<string, number> = {}
    for (const m of game.moves) {
      if (m.is_user_move && m.classification) {
        counts[m.classification] = (counts[m.classification] || 0) + 1
      }
    }
    return counts
  }, [game])

  // Board sizing is computed from the GRID container's dimensions, not the
  // slot's. The slot's width is `column_width - 26` and the column is pinned
  // to `boardSize + 26`, so measuring the slot creates a circular dependency:
  // once boardSize lands on any value (e.g. on first render before the game
  // data loads and the right column stretches the row), the column pins to
  // it and the slot width pins back to the same boardSize — subsequent
  // resizes can't push the board larger because slot_w ≡ boardSize.
  //
  // The grid container's width comes from its block-level parent (page
  // wrapper, w-full) and, from lg on, its height from `flex-1` of the
  // definite-height wrapper. Both are independent of boardSize, so the math
  // doesn't get stuck. From lg on we subtract the known fixed chrome (right
  // col + gaps + eval bar; nav buttons + chart + gaps) to get the max square:
  // the board grows with the window's height and the width that is left,
  // with no fixed cap. Below lg the columns are stacked and the grid's height
  // is its content, so the board takes the column's width (minus the eval
  // bar), at most a share of the window height.
  //
  // The window is watched as well as the grid: the right column changes
  // width at 2xl/3xl, where the (capped) page width may not change, and
  // below lg the window height alone can change the board.
  //
  // Callback ref via useState so the effect re-runs when the grid actually
  // mounts (after the loading guard returns).
  const [gridEl, setGridEl] = useState<HTMLDivElement | null>(null)
  const [layout, setLayout] = useState({ board: 0, right: 340 })
  const boardSize = layout.board
  const rightCol = layout.right
  useEffect(() => {
    if (!gridEl) return
    const recompute = () => {
      const right = rightColumnWidth()
      const sideBySide = window.matchMedia('(min-width: 64rem)').matches
      const dim = sideBySide
        ? Math.min(gridEl.clientWidth - right - GRID_GAP - EVAL_COL, gridEl.clientHeight - BELOW_BOARD)
        : Math.min(gridEl.clientWidth - EVAL_COL, window.innerHeight * STACKED_MAX_HEIGHT)
      const board = Math.max(64, Math.floor(dim / 8) * 8)
      setLayout((prev) => (prev.board === board && prev.right === right ? prev : { board, right }))
    }
    recompute()
    const ro = new ResizeObserver(recompute)
    ro.observe(gridEl)
    window.addEventListener('resize', recompute)
    return () => {
      ro.disconnect()
      window.removeEventListener('resize', recompute)
    }
  }, [gridEl])

  // While the game loads: the page's frame with the real grid (the same ref,
  // so the board's square is measured as the board will be), placeholders in it.
  if (query.isLoading) {
    return (
      <GameReviewSkeleton gridRef={setGridEl} boardSize={boardSize} rightCol={rightCol} engineOn={engineOn} />
    )
  }
  if (query.isError && !isApiError(query.error, 404)) {
    return (
      <QueryError
        message="Could not load this game."
        error={query.error}
        onRetry={() => query.refetch()}
      />
    )
  }
  if (!game) {
    return (
      <div className="py-10 text-center">
        <p className="text-lg mb-2" style={{ color: 'var(--text-primary)' }}>Game not found</p>
        <p className="text-sm mb-4" style={{ color: 'var(--text-secondary)' }}>
          There is no game with this address in the local database.
        </p>
        <Link to={backFrom ?? '/'} className="text-sm text-indigo-400 hover:text-indigo-300 inline-flex items-center gap-1">
          <BackIcon aria-hidden className="size-4 shrink-0" />
          Back
        </Link>
      </div>
    )
  }

  const userIsWhite = game.user_color === 'white'
  const userAccuracy = userIsWhite ? game.accuracy.white : game.accuracy.black
  const oppAccuracy = userIsWhite ? game.accuracy.black : game.accuracy.white
  const backTo = backFrom ?? (hasHistory ? null : `/players/${game.player_id}/games`)

  const copyPgn = async () => {
    try {
      await copyText(game.pgn)
      setCopied('done')
    } catch {
      setCopied('failed')
    }
    setTimeout(() => setCopied('idle'), 2000)
  }
  // The annotated PGN comes from the backend (evals, NAGs, best lines, note).
  const copyAnnotated = async () => {
    try {
      await copyText(getAnnotatedPgn(game.id).then((r) => r.pgn))
      setCopiedAnnotated('done')
    } catch {
      setCopiedAnnotated('failed')
    }
    setTimeout(() => setCopiedAnnotated('idle'), 2000)
  }
  const boardOrientation: 'white' | 'black' = userIsWhite ? 'white' : 'black'
  const currentMove = currentPly > 0 ? game.moves[currentPly - 1] : null

  // The game analysis of the *mainline* position: moves[currentPly] is the
  // next move in the game, whose position_before is what's on the board.
  // Variations have no stored analysis.
  const nextMove: GameMove | null = !variation && currentPly < game.moves.length ? game.moves[currentPly] : null
  const bestUci = nextMove?.best_move_uci ?? null
  const storedArrow = bestUci && bestUci.length >= 4
    ? [{ startSquare: bestUci.slice(0, 2), endSquare: bestUci.slice(2, 4), color: engineArrowColor(0) }]
    : []
  // The engine's line from this position, converted to SAN by the backend.
  const stored: StoredAnalysis | null = nextMove && bestUci && nextMove.best_line_san.length > 0
    ? { uci: bestUci, line: nextMove.best_line_san, ply: nextMove.ply }
    : null

  // Arrows on the board: the live engine's top moves when available, else the
  // stored best move (mainline only).
  const engineArrows = engineLines
    .filter((l) => l.best_move_uci && l.best_move_uci.length >= 4)
    .map((l, i) => ({
      startSquare: l.best_move_uci!.slice(0, 2),
      endSquare: l.best_move_uci!.slice(2, 4),
      color: engineArrowColor(i),
    }))
  const boardArrows = engineArrows.length > 0 ? engineArrows : storedArrow

  // Eval bar: live engine eval for the displayed position when ready, else the
  // mainline stored eval. Variations with the engine off get a neutral bar.
  const topLine = engineLines[0]
  let evalBarCp: number | null = null
  let evalBarMate: number | null = null
  if (engineReady && topLine) {
    evalBarCp = topLine.eval_cp
    evalBarMate = topLine.eval_mate
  } else if (!variation && currentMove) {
    evalBarCp = currentMove.eval_after_cp ?? null
  }

  // Whether the game is over at the displayed position.
  const gameOver = !variation && currentPly === game.moves.length
  const topPlayer = userIsWhite
    ? { name: game.black_username, rating: game.black_rating, color: 'black' as const, isUser: false }
    : { name: game.white_username, rating: game.white_rating, color: 'white' as const, isUser: false }
  const bottomPlayer = userIsWhite
    ? { name: game.white_username, rating: game.white_rating, color: 'white' as const, isUser: true }
    : { name: game.black_username, rating: game.black_rating, color: 'black' as const, isUser: true }
  const topToMove = !gameOver && ((topPlayer.color === 'white') === whiteToMove)
  const bottomToMove = !gameOver && ((bottomPlayer.color === 'white') === whiteToMove)

  const shownPly = variation ? variation.fromPly + variation.cursor : currentPly

  // The width of board column + gap + right column. From lg on the top bar
  // and the status line are capped to it, so their right edge lands on the
  // move list's right edge; from 2xl on everything is centred in the page
  // (the grid's tracks via justify-center, the bars via mx-auto + w-full).
  const capped = CAPPED

  return (
    // Page wrapper sized to exactly (viewport - nav 52 - main py-6 = 100px).
    // The grid below flex-fills the remaining space, so we don't depend on a
    // magic deduction that has to stay in sync with the header chrome — when
    // the meta bar's height drifts by a few px, no scrollbar appears.
    <div
      className={PAGE_FRAME}
      style={{ '--top-bar-w': topBarWidth(boardSize, rightCol) } as React.CSSProperties}
    >
      {/* Game meta header — back button is inline so we don't burn a whole
          row on a single 36px link. Width capped on lg+ (see topBarW). */}
      <div
        className={`${META_BAR} flex-wrap gap-y-1 ${capped}`}
      >
        {backTo ? (
          <Link
            to={backTo}
            className="inline-flex items-center gap-1 hover:text-indigo-400 transition-colors whitespace-nowrap"
            style={{ color: 'var(--text-secondary)' }}
          >
            <BackIcon aria-hidden className="size-4 shrink-0" />
            Back
          </Link>
        ) : (
          <button
            onClick={() => navigate(-1)}
            className="inline-flex items-center gap-1 hover:text-indigo-400 transition-colors whitespace-nowrap"
            style={{ color: 'var(--text-secondary)' }}
          >
            <BackIcon aria-hidden className="size-4 shrink-0" />
            Back
          </button>
        )}
        <span style={{ color: 'var(--text-muted)' }}>&middot;</span>
        {/* Opening, tempo and date, then the result. The group grows into
            the free space but never below 16rem: with too little room the
            row wraps (the buttons go to the next line) instead of squeezing
            the group under its neighbours. Inside, a long opening name is
            cut off and the tempo and date wrap as a whole. */}
        <div
          className="flex flex-wrap items-center gap-x-2 gap-y-0.5 min-w-0 flex-[1_1_16rem]"
          style={{ color: 'var(--text-secondary)' }}
        >
          <span className="truncate max-w-full">{game.opening_name || game.eco || 'Unknown opening'}</span>
          <span style={{ color: 'var(--text-muted)' }} aria-hidden>&middot;</span>
          <span className="whitespace-nowrap">{game.time_class} {game.time_control}</span>
          <span style={{ color: 'var(--text-muted)' }} aria-hidden>&middot;</span>
          <span className="whitespace-nowrap">{formatDate(game.played_at)}</span>
          <ResultBadge result={game.user_result} variant="pill" className="text-sm font-medium whitespace-nowrap">
            {game.result} &middot; {resultPhrase(game.user_result)}
          </ResultBadge>
        </div>
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <button
          type="button"
          onClick={() => bookmarkMutation.mutate(!game.is_bookmarked)}
          aria-pressed={game.is_bookmarked}
          aria-label={game.is_bookmarked ? 'Remove bookmark' : 'Bookmark this game'}
          title={game.is_bookmarked ? 'Bookmarked: click to remove' : 'Bookmark this game'}
          className="px-1.5 py-0.5 rounded border border-gray-600 text-sm leading-none hover:border-indigo-500 transition-colors focus-visible:outline-2 focus-visible:outline-[var(--focus-ring)]"
          style={{ color: game.is_bookmarked ? 'var(--warning)' : 'var(--text-secondary)' }}
        >
          <span aria-hidden>{game.is_bookmarked ? '★' : '☆'}</span>
        </button>
        {game.pgn && (
          <button
            onClick={copyPgn}
            className="px-2 py-0.5 rounded border border-gray-600 text-xs whitespace-nowrap hover:border-indigo-500 transition-colors"
            style={{ color: copied === 'failed' ? 'var(--text-danger)' : 'var(--text-secondary)' }}
            title="Copy this game's PGN to the clipboard"
          >
            {copied === 'done' ? 'Copied ✓' : copied === 'failed' ? 'Copy failed' : 'Copy PGN'}
          </button>
        )}
        <button
          type="button"
          onClick={copyAnnotated}
          className="px-2 py-0.5 rounded border border-gray-600 text-xs whitespace-nowrap hover:border-indigo-500 transition-colors"
          style={{ color: copiedAnnotated === 'failed' ? 'var(--text-danger)' : 'var(--text-secondary)' }}
          title="Copy the PGN with evaluations, clock times, ?! ? ?? marks, the best line at each error and your note"
        >
          {copiedAnnotated === 'done' ? 'Copied ✓' : copiedAnnotated === 'failed' ? 'Copy failed' : 'Copy annotated PGN'}
        </button>
        <button
          type="button"
          onClick={() => saveMutation.mutate()}
          disabled={saveMutation.isPending}
          className="px-2 py-0.5 rounded border border-gray-600 text-xs whitespace-nowrap hover:border-indigo-500 transition-colors disabled:opacity-50"
          style={{ color: 'var(--text-secondary)' }}
          title="Save the annotated PGN as a file in your Downloads folder"
        >
          {saveMutation.isPending ? 'Saving…' : 'Save annotated PGN'}
        </button>
        <SourceLink url={game.source_url} provider={game.provider} variant="button" />
        </div>
      </div>
      {bookmarkMutation.isError && (
        <p className={`text-xs mb-2 ${capped}`} role="alert" style={{ color: 'var(--text-danger)' }}>
          Could not change the bookmark: {bookmarkMutation.error.message}
        </p>
      )}
      <div role="status" aria-live="polite" className={capped}>
        {saved && (
          <p className="text-xs mb-2 flex items-center gap-2 break-all"
            style={{ color: saved.ok ? 'var(--success)' : 'var(--text-danger)' }}>
            <span>{saved.text}</span>
            <button type="button" onClick={() => setSaved(null)} aria-label="Dismiss"
              className="px-1 rounded hover:bg-raised" style={{ color: 'var(--text-muted)' }}>
              ×
            </button>
          </p>
        )}
      </div>

      {/* Left grid column is pinned to (boardSize + 26) on lg+ via the
          --board-col CSS variable: that's exactly eval-bar (22) + gap-1 (4) +
          board, so the right column (--right-col, 340/380/420 px by window
          width) hugs the board with just the gap-4 (16px) between them.
          Falls back to 1fr until boardSize is measured, and the stacked
          layout below lg is unaffected (grid-cols-1 still wins).
          flex-1 min-h-0 lets the grid claim the remaining viewport height.
          grid-rows-1 (= minmax(0, 1fr)) makes the single row fill that height
          rather than auto-sizing to right-column content — which is what
          enables the move list's flex-1 + overflow-y-auto to scroll inside
          a bounded right column. */}
      <div
        ref={setGridEl}
        className={BOARD_GRID}
        style={gridColumns(boardSize, rightCol)}
      >
        {/* Left: board + nav + eval graph. Player strips moved to the right
            column so the board can claim the full vertical space here. */}
        <div className="flex flex-col min-h-0">
          {/* The row is exactly as tall as the board, so the eval bar
              (self-stretch) is too, and the nav buttons and the graph sit
              right under the board. Below lg the board may be narrower than
              the column (height limit): then bar + board are centred. */}
          <div
            className={BOARD_ROW}
            style={boardSize > 0 ? { height: boardSize } : undefined}
          >
            <EvalBar cp={evalBarCp} mate={evalBarMate} flipped={boardOrientation === 'black'} />

            {/* The board is sized to a multiple of 8 pixels so the
                chessboard's 1fr×8 grid never falls on a sub-pixel boundary
                (which produces white hairline gaps between squares). Sizing
                is computed from the parent grid container (see the boardSize
                effect above). Pieces can be dragged (or clicked, then the
                target clicked) to explore a variation. */}
            {boardSize > 0 && (
              <div className="shrink-0 relative" style={{ width: boardSize, height: boardSize }}>
                <Chessboard options={{
                  position: displayFen ?? START_FEN,
                  boardOrientation: boardOrientation,
                  allowDragging: true,
                  onPieceDrop: onPieceDrop,
                  onSquareClick: onSquareClick,
                  squareStyles: squareStyles,
                  arrows: boardArrows,
                }} />
                {lastMove?.classification && (
                  <BoardClassification
                    classification={lastMove.classification}
                    square={lastMove.to}
                    boardSize={boardSize}
                    flipped={boardOrientation === 'black'}
                  />
                )}
              </div>
            )}
          </div>

          {/* Navigation buttons */}
          <div className="flex items-center justify-center gap-1.5 mt-1">
            <NavBtn
              onClick={() => prevError !== undefined && goMainline(prevError)}
              label="⟨!"
              title="Previous error of yours (P)"
              disabled={prevError === undefined}
            />
            <NavBtn onClick={() => goMainline(0)} label="⟨⟨" title="Jump to start (Home)" />
            <NavBtn onClick={stepBack} label="⟨" title="Previous move (←)" />
            <span className="text-xs px-2 font-mono min-w-[64px] text-center" style={{ color: 'var(--text-secondary)' }}>
              {shownPly > 0 ? `${Math.ceil(shownPly / 2)}.${shownPly % 2 === 1 ? '..' : ''}` : 'Start'}
            </span>
            <NavBtn onClick={stepForward} label="⟩" title="Next move (→)" />
            <NavBtn onClick={() => goMainline(moveCount)} label="⟩⟩" title="Jump to end (End)" />
            <NavBtn
              onClick={() => nextError !== undefined && goMainline(nextError)}
              label="!⟩"
              title="Next error of yours: inaccuracy or worse (N)"
              disabled={nextError === undefined}
            />
          </div>

          {/* Eval graph — width pinned to (eval-bar 22 + gap-1 4 + boardSize)
              so its left edge lines up with the eval bar above and its right
              edge stops at the board's right edge (mx-auto: centred like the
              board below lg). No internal padding so the
              plot area fills the row edge-to-edge (plus the chart's own 4px
              margin, which keeps the leftmost/rightmost dots from clipping). */}
          <div
            // Keyboard: focusable as a slider over the moves. The arrow keys,
            // Home and End are handled by the page-wide handler above (which
            // also serves the board), so there is no second handler here
            // that would move two plies per key press. Focus shows a ring.
            role="slider"
            tabIndex={0}
            aria-label="Evaluation graph: move through the game"
            aria-valuemin={0}
            aria-valuemax={moveCount}
            aria-valuenow={currentPly}
            aria-valuetext={currentPly === 0
              ? 'Start position'
              : `Move ${Math.ceil(currentPly / 2)}${currentPly % 2 === 1 ? '' : '...'} ${game.moves[currentPly - 1]?.san ?? ''}`}
            className="rounded-lg mt-1 mx-auto max-w-full relative overflow-hidden focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--focus-ring)]"
            style={{
              height: 80,
              background: 'var(--evalchart-bg)',
              width: boardSize > 0 ? boardSize + EVAL_COL : '100%',
            }}
          >
            <ResponsiveContainer width="100%" height="100%">
              <AreaChart data={evalData} margin={{ top: 4, right: 4, left: 4, bottom: 4 }}
                // The surrounding slider is the one keyboard stop; Recharts'
                // own keyboard layer would add a second, invisible one.
                accessibilityLayer={false}
                onClick={(e) => {
                  if (e?.activeLabel != null) goMainline(Math.round(Number(e.activeLabel)))
                }}
                onMouseMove={(e) => {
                  if (e?.activeLabel != null) setHoverPly(Math.round(Number(e.activeLabel)))
                }}
                onMouseLeave={() => setHoverPly(null)}>
                {/* Phase bands sit behind everything else */}
                {phaseBands.map((b, i) => (
                  <ReferenceArea
                    key={`phase-${i}`}
                    x1={b.from}
                    x2={b.to}
                    y1={-5}
                    y2={5}
                    fill={PHASE_COLORS[b.phase] ?? '#64748b'}
                    fillOpacity={0.18}
                    stroke="none"
                    ifOverflow="hidden"
                  />
                ))}
                {/* Domain bounded by the real move count, NOT evalData.length —
                    the array now also contains synthetic zero-crossing rows
                    at fractional plys, so evalData.length overshoots the last
                    move and leaves blank space on the right of the chart. */}
                <XAxis dataKey="ply" type="number" domain={[1, Math.max(1, game.moves.length)]} hide />
                <YAxis domain={[-5, 5]} hide />
                <ReferenceLine y={0} stroke="var(--evalchart-zero)" strokeWidth={1} />
                {/* Three Areas sharing the same data array (which now contains
                    synthetic (ply, 0) points at every zero crossing): two
                    solid fills clamped to their half of the y-axis, one
                    stroke-only Area for the real curve. type="linear" so each
                    fill polygon's edges go straight between data points —
                    monotone splines could undershoot the synthetic zero
                    anchors and bleed across the zero line. */}
                <Area
                  type="linear"
                  dataKey="evalWhite"
                  stroke="none"
                  fill="var(--evalchart-white)"
                  fillOpacity={1}
                  isAnimationActive={false}
                  baseValue={0}
                  dot={false}
                  activeDot={false}
                  connectNulls
                />
                <Area
                  type="linear"
                  dataKey="evalBlack"
                  stroke="none"
                  fill="var(--evalchart-black)"
                  fillOpacity={1}
                  isAnimationActive={false}
                  baseValue={0}
                  dot={false}
                  activeDot={false}
                  connectNulls
                />
                <Area
                  type="linear"
                  dataKey="eval"
                  stroke="var(--evalchart-curve)"
                  strokeWidth={1.5}
                  fill="none"
                  isAnimationActive={false}
                  baseValue={0}
                  dot={false}
                  activeDot={{ r: 0, fill: 'transparent', stroke: 'transparent' }}
                  connectNulls
                />
                {/* Hover cursor — only when it would land on a different
                    integer ply than the selected one, so we never stack two
                    lines on the same ply. */}
                {hoverPly != null && hoverPly !== currentPly && hoverPly >= 1 && (
                  <ReferenceLine x={hoverPly} stroke="var(--evalchart-cursor)" strokeWidth={1} strokeOpacity={0.5} ifOverflow="hidden" />
                )}
                {/* Current-ply cursor (the branch point while exploring) */}
                {currentPly >= 1 && (
                  <ReferenceLine x={currentPly} stroke="var(--evalchart-cursor)" strokeWidth={1.5} ifOverflow="hidden" />
                )}
                {/* Blunder / mistake / miss / inaccuracy markers */}
                {errorDots.map((d, i) => (
                  <ReferenceDot
                    key={`err-${i}`}
                    x={d.ply}
                    y={d.eval}
                    r={3.5}
                    fill={classChartColor(d.classification)}
                    stroke="var(--cls-chart-outline)"
                    strokeWidth={1.5}
                    ifOverflow="visible"
                  />
                ))}
                {/* Tooltip kept only so AreaChart fires mouse events; cursor
                    and popup are both suppressed — the hover line above is
                    ours so it can snap to integer plys. */}
                <Tooltip
                  isAnimationActive={false}
                  wrapperStyle={{ display: 'none' }}
                  cursor={false}
                  content={() => null}
                />
              </AreaChart>
            </ResponsiveContainer>
          </div>
        </div>

        {/* Right panel — player headers + analysis */}
        <div className={RIGHT_PANEL}>
          {/* Player strips at the top so the names sit beside the board
              instead of above/below it. Opponent first, then the user, so
              the column reads top-to-bottom like a scoresheet. */}
          <PlayerStrip {...topPlayer} toMove={topToMove} />
          <PlayerStrip {...bottomPlayer} toMove={bottomToMove} />

          {/* Variation breadcrumb — only while exploring a side line. */}
          {variation && (
            <VariationBar
              variation={variation}
              onJump={jumpVariation}
              onReturn={() => goMainline(variation.fromPly)}
            />
          )}

          {/* The analysis of what's on the board: the live engine's lines, or
              the game analysis' best line, and the move played. */}
          <AnalysisPanel
            engineOn={engineOn}
            onToggle={() => setEngineOn((v) => !v)}
            lines={engineLines}
            loading={engineLoading}
            error={engineError}
            reduced={engineReduced}
            gameOver={engineReady && !!engineData?.game_over}
            stored={stored}
            played={stored || nextMove?.classification ? nextMove : null}
            onPlay={playUci}
          />

          {/* Accuracy & classification summary */}
          <div className={PANEL_CARD}>
            {userAccuracy != null ? (
              <div className="flex items-baseline justify-between gap-2">
                <div className="flex items-baseline gap-1.5">
                  <span className="text-2xl font-bold text-indigo-400">{userAccuracy}%</span>
                  <span className="text-xs inline-flex items-center gap-1" style={{ color: 'var(--text-muted)' }}>
                    Accuracy
                    <InfoTip label="How accuracy is calculated">
                      <strong>Accuracy</strong> = mean per-move accuracy across your moves.
                      Each move is scored 0-100 by how much it dropped your win probability
                      versus the engine's best line (Lichess/chess.com formula). Mate scores
                      are clamped so one missed mate can't tank the whole game.
                    </InfoTip>
                  </span>
                </div>
                {oppAccuracy != null && (
                  <span className="text-xs" style={{ color: 'var(--text-muted)' }}>
                    Opponent: {oppAccuracy}%
                  </span>
                )}
              </div>
            ) : (
              <div className="text-sm text-center" style={{ color: 'var(--text-muted)' }}>Not yet analyzed</div>
            )}
            <div className="flex items-center justify-between mt-1 mb-1">
              <span className="text-[11px] uppercase tracking-wide" style={{ color: 'var(--text-muted)' }}>
                Move classifications
              </span>
              <InfoTip label="Move classification definitions" wide align="right">
                <div className="space-y-1.5">
                  {CLASS_ORDER.map((cls) => (
                    <div key={cls} className="flex gap-2">
                      <span
                        className="font-bold capitalize whitespace-nowrap inline-flex items-center gap-1 self-start"
                        style={{ color: classColor(cls), minWidth: 84 }}
                      >
                        <ClassificationIcon classification={cls} size={14} label={null} />
                        {cls}
                      </span>
                      <span className="text-[11px]" style={{ color: 'var(--text-secondary)' }}>
                        {CLASS_DESCRIPTIONS[cls]}
                      </span>
                    </div>
                  ))}
                </div>
              </InfoTip>
            </div>
            <div className={CLASS_GRID}>
              {CLASS_ORDER.map((cls) => (
                <div key={cls} className="flex items-center gap-1.5 min-w-0 leading-5">
                  <ClassificationIcon classification={cls} size={16} label={null} />
                  <span className="font-bold text-sm tabular-nums" style={{ color: classColor(cls) }}>
                    {classCounts[cls] || 0}
                  </span>
                  <span className="capitalize" style={{ color: 'var(--text-muted)' }}>{cls}</span>
                </div>
              ))}
            </div>
          </div>

          <GameNotes key={game.id} gameId={game.id} playerId={game.player_id} initial={game.notes ?? ''} />

          {/* Current move info — mainline only (the variation bar covers the
              explored line). */}
          {!variation && currentMove && (
            <div className={PANEL_CARD}>
              <div className="flex items-center justify-between">
                <span className="font-mono text-white">
                  {Math.ceil(currentMove.ply / 2)}{currentMove.ply % 2 === 1 ? '.' : '...'} {currentMove.san}
                </span>
                {currentMove.classification && (
                  <ClassificationBadge classification={currentMove.classification} variant="outline" />
                )}
              </div>
              <div className="text-xs" style={{ color: 'var(--text-muted)' }}>
                {currentMove.eval_after_cp != null && (
                  <span>Eval: {currentMove.eval_after_cp > 0 ? '+' : ''}{(currentMove.eval_after_cp / 100).toFixed(1)}</span>
                )}
                {currentMove.cp_loss != null && currentMove.cp_loss > 0 && (
                  <span className="ml-3">Loss: {(currentMove.cp_loss / 100).toFixed(2)}</span>
                )}
                {currentMove.phase && <span className="ml-3 capitalize">{currentMove.phase}</span>}
                {currentMove.clock_remaining_ms != null && (
                  <span className="ml-3">{formatClock(currentMove.clock_remaining_ms)}</span>
                )}
              </div>
            </div>
          )}

          {/* Move list — `flex-1 min-h-0` fills the remaining height of the
              right column. Since the parent grid row is height-capped above,
              it ends where the grid ends (level with the eval chart when the
              board is limited by height). Below lg the columns are stacked and the list gets a
              maximum height with its own scrollbar, so a long game doesn't
              make the page endless. Clicking a move returns to the mainline
              at that ply. Both sides' moves have the colour and the icon of
              their classification. */}
          <div className={`bg-card border border-gray-700 rounded-lg p-3 overflow-y-auto ${MOVE_LIST_SIZE}`}>
            <div className="grid grid-cols-[32px_minmax(0,1fr)_minmax(0,1fr)] gap-y-0.5 text-sm">
              {game.moves.reduce<Array<{ num: number; white?: typeof game.moves[0]; black?: typeof game.moves[0] }>>(
                (acc, move) => {
                  if (move.ply % 2 === 1) acc.push({ num: Math.ceil(move.ply / 2), white: move })
                  else if (acc.length > 0) acc[acc.length - 1].black = move
                  return acc
                }, []
              ).map((row) => (
                <MoveRow key={row.num} num={row.num} white={row.white} black={row.black}
                  currentPly={variation ? -1 : currentPly} onSelect={goMainline} />
              ))}
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}

// Your note on the game. Saved when the field loses focus or after a short
// pause in typing; the status text says whether it is saved. Without text it
// is one low row; it grows to the full field when it gets the focus and stays
// so while it has text or something isn't saved. Both forms are the same
// elements with other classes, so the focus and the live region stay.
const NOTE_SAVE_DELAY_MS = 1200

function GameNotes({ gameId, playerId, initial }: { gameId: string; playerId: string; initial: string }) {
  const queryClient = useQueryClient()
  const [text, setText] = useState(initial)
  const [savedText, setSavedText] = useState(initial)
  const [status, setStatus] = useState<{ kind: 'idle' | 'saving' | 'saved' | 'error'; message?: string }>({ kind: 'idle' })
  const tooLong = text.length > GAME_NOTES_MAX_CHARS
  const [focused, setFocused] = useState(false)
  const small = !focused && text === '' && savedText === ''
    && status.kind !== 'saving' && status.kind !== 'error'

  // Leaving an empty note by clicking elsewhere: the field may only shrink
  // once the mouse button is up again and the click has landed. Shrinking on
  // the press would move everything below it away from under the pointer.
  const fieldRef = useRef<HTMLTextAreaElement>(null)
  const pointerDown = useRef(false)
  useEffect(() => {
    if (!focused) return
    const down = () => { pointerDown.current = true }
    const up = () => { pointerDown.current = false }
    window.addEventListener('pointerdown', down, true)
    window.addEventListener('pointerup', up, true)
    window.addEventListener('pointercancel', up, true)
    return () => {
      pointerDown.current = false
      window.removeEventListener('pointerdown', down, true)
      window.removeEventListener('pointerup', up, true)
      window.removeEventListener('pointercancel', up, true)
    }
  }, [focused])
  const shrink = () => {
    const done = () => setTimeout(() => {
      if (document.activeElement !== fieldRef.current) setFocused(false)
    }, 0)
    if (!pointerDown.current) { done(); return }
    const stop = new AbortController()
    const released = () => { stop.abort(); done() }
    window.addEventListener('pointerup', released, { signal: stop.signal })
    window.addEventListener('pointercancel', released, { signal: stop.signal })
  }

  const save = useCallback(async (value: string) => {
    if (value === savedText || value.length > GAME_NOTES_MAX_CHARS) return
    setStatus({ kind: 'saving' })
    try {
      const out = await updateGame(gameId, { notes: value })
      setSavedText(value)
      setStatus({ kind: 'saved' })
      const prev = queryClient.getQueryData<GameDetail>(['game', gameId])
      if (prev) queryClient.setQueryData<GameDetail>(['game', gameId], { ...prev, notes: out.notes })
      queryClient.invalidateQueries({ queryKey: ['games', playerId] })
    } catch (e) {
      setStatus({ kind: 'error', message: e instanceof Error ? e.message : 'unknown error' })
    }
  }, [gameId, playerId, queryClient, savedText])

  // Save after a pause in typing.
  useEffect(() => {
    if (text === savedText) return
    const t = setTimeout(() => { void save(text) }, NOTE_SAVE_DELAY_MS)
    return () => clearTimeout(t)
  }, [text, save, savedText])

  let statusText = ''
  if (tooLong) statusText = `Too long: at most ${GAME_NOTES_MAX_CHARS.toLocaleString()} characters. Not saved.`
  else if (status.kind === 'saving') statusText = 'Saving…'
  else if (status.kind === 'saved' && text === savedText) statusText = 'Saved ✓'
  else if (status.kind === 'error') statusText = `Not saved: ${status.message}`
  else if (text !== savedText) statusText = 'Unsaved changes'

  return (
    <div className={`bg-card border border-gray-700 rounded-lg px-3 ${small ? 'py-1.5 flex items-center' : 'py-2'}`}>
      <label htmlFor={`notes-${gameId}`}
        className={`text-[11px] uppercase tracking-wide ${small ? 'shrink-0 mr-2' : 'block mb-1'}`}
        style={{ color: 'var(--text-muted)' }}>
        Your note
      </label>
      <textarea
        ref={fieldRef}
        id={`notes-${gameId}`}
        value={text}
        onChange={(e) => setText(e.target.value)}
        onFocus={() => setFocused(true)}
        onBlur={() => { void save(text); shrink() }}
        rows={small ? 1 : 2}
        aria-describedby={`notes-status-${gameId}`}
        placeholder="What to remember from this game…"
        // h-7! also undoes a height the user gave the field with its handle.
        className={`block text-sm rounded border px-2 focus-visible:outline-2 focus-visible:outline-[var(--focus-ring)] ${small
          ? 'flex-1 min-w-0 h-7! py-[3px] resize-none overflow-hidden whitespace-nowrap'
          : 'w-full py-1 resize-y'}`}
        style={{ background: 'var(--bg-primary)', borderColor: 'var(--border)', color: 'var(--text-primary)' }}
      />
      <p id={`notes-status-${gameId}`} role="status" aria-live="polite"
        className={`text-[11px] ${small ? 'shrink-0 not-empty:ml-2' : 'mt-0.5 min-h-[1.5em]'}`}
        style={{
          color: tooLong || status.kind === 'error'
            ? 'var(--text-danger)'
            : status.kind === 'saved' ? 'var(--success)' : 'var(--text-muted)',
        }}>
        {statusText}
      </p>
    </div>
  )
}

function NavBtn({ onClick, label, title, disabled = false }: {
  onClick: () => void
  label: string
  title?: string
  disabled?: boolean
}) {
  return (
    <button
      onClick={onClick}
      title={title}
      aria-label={title}
      disabled={disabled}
      className="w-7 h-7 rounded flex items-center justify-center bg-card border border-gray-600 hover:bg-gray-700 text-xs transition-colors disabled:opacity-40 disabled:hover:bg-card"
      style={{ color: 'var(--text-primary)' }}
    >
      {label}
    </button>
  )
}

function PlayerStrip({ name, rating, color, isUser, toMove }: {
  name: string
  rating: number | null
  color: 'white' | 'black'
  isUser: boolean
  toMove: boolean
}) {
  return (
    <div className="flex items-center gap-2 px-3 py-2 bg-card border border-gray-700 rounded">
      <span
        className="inline-block rounded-sm border"
        style={{
          width: 14,
          height: 14,
          background: color === 'white' ? '#f1f5f9' : '#0b0b14',
          borderColor: color === 'white' ? '#cbd5e1' : '#6b7280',
        }}
        aria-label={`${color} pieces`}
      />
      <span className="text-white font-semibold truncate">{name}</span>
      {rating != null && (
        <span className="text-xs" style={{ color: 'var(--text-muted)' }}>({rating})</span>
      )}
      {isUser && (
        <span className="text-[10px] font-bold uppercase tracking-wide bg-indigo-600/30 text-indigo-300 px-1.5 py-0.5 rounded">
          You
        </span>
      )}
      {toMove && (
        <span className="ml-auto text-xs font-medium" style={{ color: 'var(--success)' }}>
          ● to move
        </span>
      )}
    </div>
  )
}

// Breadcrumb for the active exploration line. Each move is clickable (jump to
// that point in the line); "Return to game" drops back onto the mainline.
function VariationBar({ variation, onJump, onReturn }: {
  variation: Variation
  onJump: (cursor: number) => void
  onReturn: () => void
}) {
  const fromNum = Math.ceil((variation.fromPly + 1) / 2)
  return (
    <section
      aria-label="Explored variation"
      className="border rounded-lg p-2.5"
      style={{ background: 'var(--bg-card)', borderColor: 'var(--focus-ring)' }}
    >
      <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-1 mb-1.5">
        <span className="text-[11px] uppercase tracking-wide font-semibold" style={{ color: 'var(--text-secondary)' }}>
          <span aria-hidden>⎇</span> Exploring from move {fromNum}
        </span>
        <button
          type="button"
          onClick={onReturn}
          className="btn-primary btn-sm"
        >
          <span aria-hidden>↩</span> Return to game
        </button>
      </div>
      <div className="flex flex-wrap gap-x-1 gap-y-0.5 text-sm font-mono leading-snug">
        {variation.moves.map((vm, j) => {
          const ply = variation.fromPly + 1 + j
          const isWhite = ply % 2 === 1
          const num = Math.ceil(ply / 2)
          const active = variation.cursor === j + 1
          return (
            <button
              type="button"
              key={j}
              onClick={() => onJump(j + 1)}
              aria-current={active ? 'step' : undefined}
              className={`px-1 rounded transition-colors ${active ? 'bg-indigo-600/30' : 'hover:bg-raised'}`}
              style={{ color: active ? 'var(--text-primary)' : 'var(--text-secondary)' }}
            >
              {(isWhite || j === 0) && (
                // On the active move's indigo tint the muted colour drops below
                // 4.5:1 (4.10:1 on a card); the secondary one keeps it.
                <span style={{ color: active ? 'var(--text-secondary)' : 'var(--text-muted)' }}>
                  {num}.{isWhite ? '' : '..'}{' '}
                </span>
              )}
              {vm.san}
            </button>
          )
        })}
      </div>
    </section>
  )
}

// White-POV eval string. Mate as "M5" / "−M3"; centipawns as "+1.20".
function formatEval(cp: number | null, mate: number | null): string {
  if (mate != null) return `${mate > 0 ? '' : '−'}M${Math.abs(mate)}`
  if (cp == null) return '—'
  const v = cp / 100
  return `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(v).toFixed(2)}`
}

/** The game analysis of a mainline position: the best move and its line (SAN,
 * starting with that move), and the ply that line starts at. */
interface StoredAnalysis {
  uci: string
  line: string[]
  ply: number
}

// The analysis of the position on the board, in one card. With the live
// engine on: up to N ranked lines (eval, best move, PV), each clickable to
// play its move into the variation explorer. Without its lines (switched off,
// unavailable or still thinking) a mainline position shows the best line the
// game analysis stored; with them that line is left out, and only its move is
// marked when the live engine prefers another one. Under either: the move
// played in the game, with its classification. In a variation there is only
// the live engine.
function AnalysisPanel({
  engineOn, onToggle, lines, loading, error, reduced, gameOver, stored, played, onPlay,
}: {
  engineOn: boolean
  onToggle: () => void
  lines: AnalyzeLine[]
  loading: boolean
  error: string | null
  reduced: boolean
  gameOver: boolean
  stored: StoredAnalysis | null
  played: GameMove | null
  onPlay: (uci: string) => void
}) {
  const depth = lines[0]?.depth
  const live = lines.length > 0
  // Which live line starts with the stored best move: usually the first
  // (nothing to say); another one is marked as the game analysis' choice; not
  // among them (-1, seldom) it is named under the lines.
  const storedRank = live && stored ? lines.findIndex((l) => l.best_move_uci === stored.uci) : 0
  return (
    <section aria-label="Analysis of this position" className={PANEL_CARD}>
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-1.5 text-[11px] uppercase tracking-wide" style={{ color: 'var(--text-muted)' }}>
          <span>Analysis</span>
          {!engineOn && <span className="normal-case">· live engine off</span>}
          {engineOn && depth != null && <span className="normal-case">· depth {depth}</span>}
          {engineOn && reduced && (
            <span className="normal-case" style={{ color: 'var(--warning)' }}
              title="Running on reduced threads while an import is in progress">· reduced (import)</span>
          )}
          {engineOn && loading && (
            <span className="normal-case text-indigo-400 animate-pulse">· analyzing…</span>
          )}
          <InfoTip label="About the analysis">
            With the switch on, Stockfish analyses whatever position is on the
            board, including any line you play out by dragging pieces. The
            arrows show its top moves for the side to move (green is the best
            one). Click a line to play that move into your variation. While a
            game import is running it analyses on reduced threads so it
            doesn't slow the import down. With the switch off, or until
            Stockfish answers, you see the best line from the game analysis.
            When the game analysis preferred another move than the live
            engine, that move is marked. Under the lines is the move played in
            the game.
          </InfoTip>
        </div>
        <button
          type="button"
          onClick={onToggle}
          role="switch"
          aria-checked={engineOn}
          aria-label="Live engine"
          title={engineOn ? 'Turn engine off' : 'Turn engine on'}
          className={`relative w-9 h-5 rounded-full transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--focus-ring)] ${engineOn ? 'bg-indigo-600' : 'bg-gray-600'}`}
        >
          <span
            className="absolute top-0.5 w-4 h-4 rounded-full bg-white transition-all"
            style={{ left: engineOn ? 18 : 2 }}
          />
        </button>
      </div>

      <div className={`mt-1 ${live || loading ? ENGINE_LINES_SIZE : ''}`}>
        {live ? (
          <div className="space-y-0.5">
            {lines.map((l, i) => (
              <button
                type="button"
                key={l.rank}
                onClick={() => l.best_move_uci && onPlay(l.best_move_uci)}
                className={`w-full flex items-center gap-2 text-left px-2 py-1 rounded cursor-pointer transition-colors hover:bg-raised ${i === 0 ? 'bg-raised' : ''}`}
                title="Play this move into your variation"
              >
                <span
                  className="font-mono text-xs font-bold tabular-nums shrink-0 w-12 text-right"
                  style={{ color: i === 0 ? 'var(--success)' : 'var(--text-secondary)' }}
                >
                  {formatEval(l.eval_cp, l.eval_mate)}
                </span>
                <span className="font-mono text-sm shrink-0" style={{ color: 'var(--text-primary)' }}>{l.best_move_san ?? '—'}</span>
                <span className="font-mono text-xs truncate" style={{ color: 'var(--text-muted)' }}>
                  {l.pv_san.slice(1, 7).join(' ')}
                </span>
                {i > 0 && i === storedRank && (
                  <span className="ml-auto shrink-0 text-[11px]" style={{ color: 'var(--text-secondary)' }}
                    title="The best move according to the analysis of the whole game">
                    game analysis
                  </span>
                )}
              </button>
            ))}
          </div>
        ) : (
          <>
            {stored && <StoredLine stored={stored} onPlay={onPlay} />}
            {error ? (
              <div className="text-xs leading-relaxed" style={{ color: 'var(--text-muted)' }} role="status">
                Live engine unavailable: {error}
              </div>
            ) : !stored && (
              <div className="text-xs" style={{ color: 'var(--text-muted)' }}>
                {!engineOn ? 'Engine off — turn on for live best moves in any position.'
                  : gameOver ? 'Game over in this position — no moves to analyse.'
                    : loading ? 'Asking Stockfish…' : 'No lines.'}
              </div>
            )}
          </>
        )}
      </div>

      {(played || storedRank === -1) && (
        <div className="mt-1 text-xs flex flex-wrap items-center justify-between gap-x-3" style={{ color: 'var(--text-muted)' }}>
          {played && <PlayedMove move={played} />}
          {stored && storedRank === -1 && (
            <span title="The best move according to the analysis of the whole game">
              Game analysis: <span className="font-mono" style={{ color: 'var(--text-secondary)' }}>{stored.line[0]}</span>
            </span>
          )}
        </div>
      )}
    </section>
  )
}

/** The best line of the game analysis; a click plays its first move, like a
 * line of the live engine. The square is the colour of its arrow. */
function StoredLine({ stored, onPlay }: { stored: StoredAnalysis; onPlay: (uci: string) => void }) {
  const [best] = stored.line
  // "12. Nf3 Nc6 13. Bb5" in three parts, with the best move standing out.
  const text = numberedLine(stored.line, stored.ply)
  const at = text.indexOf(best)
  return (
    <button
      type="button"
      onClick={() => onPlay(stored.uci)}
      title="Play this move into your variation"
      className="w-full text-left px-2 py-1 rounded cursor-pointer bg-raised"
    >
      <span className="flex items-center gap-1.5 text-[11px]" style={{ color: 'var(--text-muted)' }}>
        <span className="inline-block rounded-sm size-2.5" style={{ background: 'var(--board-arrow-best)' }} aria-hidden />
        Best in the game analysis
      </span>
      <span className="block font-mono text-xs leading-5" style={{ color: 'var(--text-secondary)' }}>
        {text.slice(0, at)}
        <span className="text-sm" style={{ color: 'var(--success)' }}>{best}</span>
        {text.slice(at + best.length)}
      </span>
    </button>
  )
}

/** "Played: ?! Nc3 (inaccuracy, -0.46)": the move of the game from this
 * position, for either side. An error also says what it cost. */
function PlayedMove({ move }: { move: GameMove }) {
  const { classification } = move
  const isError = (ERROR_CLASSES as readonly string[]).includes(classification ?? '')
  // The evals are White's; the loss is told from the side that moved.
  const sign = move.ply % 2 === 1 ? 1 : -1
  const own = (cp: number | null) => (cp == null ? null : cp * sign)
  const loss = isError && move.cp_loss
    ? `, ${formatMoveLoss(move.cp_loss, own(move.eval_before_cp), own(move.eval_after_cp))}`
    : ''
  return (
    <span className="inline-flex items-center gap-1">
      Played:
      {classification && <ClassificationIcon classification={classification} size={14} label={null} />}
      <span className="font-mono" style={{ color: classification ? classColor(classification) : 'var(--text-secondary)' }}>
        {move.san}
      </span>
      {classification && <span>({classification}{loss})</span>}
    </span>
  )
}

function MoveRow({ num, white, black, currentPly, onSelect }: {
  num: number
  white?: { ply: number; san: string; classification: string | null }
  black?: { ply: number; san: string; classification: string | null }
  currentPly: number
  onSelect: (ply: number) => void
}) {
  return (
    <>
      <span style={{ color: 'var(--text-muted)' }} className="text-xs self-center">{num}.</span>
      {white ? <MoveCell move={white} isActive={currentPly === white.ply} onClick={() => onSelect(white.ply)} /> : <span />}
      {black ? <MoveCell move={black} isActive={currentPly === black.ply} onClick={() => onSelect(black.ply)} /> : <span />}
    </>
  )
}

function MoveCell({ move, isActive, onClick }: {
  move: { san: string; classification: string | null }
  isActive: boolean
  onClick: () => void
}) {
  return (
    <button onClick={onClick}
      className={`flex items-center gap-1 min-w-0 text-left px-1.5 py-0.5 rounded cursor-pointer text-sm ${isActive ? 'bg-indigo-600/30' : 'hover:bg-raised'}`}
      style={{ color: move.classification ? classColor(move.classification) : 'var(--text-primary)' }}>
      {/* A slot of its own, also without a classification: the moves line up. */}
      <span className="w-4 shrink-0 flex">
        {move.classification && <ClassificationIcon classification={move.classification} />}
      </span>
      <span className="truncate">{move.san}</span>
    </button>
  )
}

/**
 * The classification icon of the move on the board, at the top right corner
 * of the square it went to, a little over the edge. On the board's right and
 * top edge it stays inside the board. It lies over the board and takes no
 * clicks, so the square under it can be clicked and dragged as always.
 */
function BoardClassification({ classification, square, boardSize, flipped }: {
  classification: string
  square: string
  boardSize: number
  flipped: boolean
}) {
  const side = boardSize / 8
  const file = square.charCodeAt(0) - 97
  const rank = Number(square[1]) - 1
  const column = flipped ? 7 - file : file
  const row = flipped ? rank : 7 - rank
  const size = Math.round(Math.max(16, Math.min(44, side * 0.4)))
  const over = size * 0.35
  return (
    <span
      className="absolute pointer-events-none"
      style={{
        left: Math.min((column + 1) * side - size + over, boardSize - size - 1),
        top: Math.max(row * side - over, 1),
        // Over the pieces (10 while they move) and the arrows (20) of
        // react-chessboard, under a dragged piece (999).
        zIndex: 25,
      }}
    >
      <ClassificationIcon
        classification={classification}
        size={size}
        ring
        label={`${classification} on ${square}`}
      />
    </span>
  )
}

function EvalBar({ cp, mate, flipped }: { cp: number | null; mate: number | null; flipped: boolean }) {
  // Lichess-style: the dark background represents black's share; an absolutely
  // positioned white block fills from the white player's side. Using absolute
  // positioning rather than a flex column avoids the percentage-height collapse
  // that left the white half invisible inside a flex parent with no resolved
  // intrinsic height.
  let whitePct: number
  let evalText: string | null
  if (mate != null) {
    whitePct = mate > 0 ? 100 : 0
    evalText = `${mate > 0 ? '' : '−'}M${Math.abs(mate)}`
  } else if (cp == null) {
    whitePct = 50
    evalText = null
  } else {
    whitePct = Math.max(2, Math.min(98, 50 + 50 * (2 / (1 + Math.exp(-0.00368208 * Math.max(-1500, Math.min(1500, cp)))) - 1)))
    evalText = Math.abs(cp) >= 1000
      ? `${cp > 0 ? '+' : '−'}${(Math.abs(cp) / 100).toFixed(0)}`
      : `${cp > 0 ? '+' : cp < 0 ? '−' : ''}${(Math.abs(cp) / 100).toFixed(1)}`
  }
  // The number sits at the bar's vertical midpoint and flips its colour based
  // on whichever side currently covers the centre line — so it's always
  // contrast-readable, no matter the orientation.
  const middleIsWhite = whitePct > 50
  return (
    <div
      className="rounded overflow-hidden relative flex-shrink-0 self-stretch"
      style={{ width: 22, background: 'var(--evalbar-black)' }}
    >
      {/* White block anchored to white's side of the board */}
      <div
        className="absolute left-0 right-0 transition-all duration-300"
        style={{
          height: `${whitePct}%`,
          background: 'var(--evalbar-white)',
          ...(flipped ? { top: 0 } : { bottom: 0 }),
        }}
      />
      {/* Midline at 50% as an "equal" reference */}
      <div
        className="absolute left-0 right-0 pointer-events-none"
        style={{ top: '50%', height: 1, background: 'rgba(0,0,0,0.35)' }}
      />
      {/* Outline over the blocks (transparent in the dark theme): keeps
          White's share visible against the light page. */}
      <div
        className="absolute inset-0 rounded pointer-events-none"
        style={{ border: '1px solid var(--evalbar-outline)' }}
      />
      {evalText && (
        <span
          className="absolute left-0 right-0 text-center font-bold leading-none select-none pointer-events-none"
          style={{
            fontSize: 10,
            top: '50%',
            transform: 'translateY(-50%)',
            color: middleIsWhite ? '#0b0b14' : '#f1f5f9',
          }}
        >
          {evalText}
        </span>
      )}
    </div>
  )
}

function formatClock(ms: number): string {
  const s = Math.floor(ms / 1000)
  const m = Math.floor(s / 60)
  const sec = s % 60
  return `${m}:${sec.toString().padStart(2, '0')}`
}
