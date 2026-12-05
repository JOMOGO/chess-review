import { useState, useMemo, useEffect } from 'react'
import { useParams, useLocation, useNavigate, useSearchParams, Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { Chessboard } from 'react-chessboard'
import {
  AreaChart, Area, XAxis, YAxis, Tooltip, ResponsiveContainer, ReferenceLine,
  ReferenceArea, ReferenceDot,
} from 'recharts'
import { getGame, isApiError, type GameMove } from '../api/client'
import { beforeMove, isUserError, parsePlyTarget, resolvePly } from '../lib/gameLinks'
import InfoTip from '../components/InfoTip'
import QueryError from '../components/QueryError'

const CLASS_COLORS: Record<string, string> = {
  best: '#22c55e',
  good: '#86efac',
  inaccuracy: '#eab308',
  mistake: '#f97316',
  blunder: '#ef4444',
  brilliant: '#06b6d4',
  miss: '#a855f7',
}

const CLASS_ICONS: Record<string, string> = {
  best: '✓',
  good: '○',
  inaccuracy: '?!',
  mistake: '?',
  blunder: '??',
  brilliant: '!!',
  miss: '⨯',
}

const PHASE_COLORS: Record<string, string> = {
  opening: '#3b82f6',
  middlegame: '#a855f7',
  endgame: '#22c55e',
}

const CLASS_DESCRIPTIONS: Record<string, string> = {
  brilliant: 'A top move that meaningfully improved your eval — finding the resource in a tactical position.',
  best: 'Matches the engine\'s top move (CPL < 10).',
  good: 'Reasonable move, gives up <40 centipawns.',
  inaccuracy: 'Suboptimal move (40-100 CPL). Cost you a small edge.',
  mistake: 'Significant error (100-300 CPL). Changed the evaluation.',
  blunder: 'Critical error (>300 CPL). Often loses material or the game.',
  miss: 'You had held a winning position (≥ +2.0 for at least 4 consecutive plies), played a non-top move, and the winning advantage evaporated. Same severity as a blunder, but specifically a "missed conversion."',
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

export default function GameReview() {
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
  // Hover cursor on the eval chart. We track this ourselves (rounded to the
  // nearest real ply) instead of letting Recharts' Tooltip draw one, because
  // its default cursor snaps to the nearest data point — which now includes
  // synthetic zero-crossing rows at fractional plys, producing a second
  // vertical line whenever the user hovered over a sign flip.
  const [hoverPly, setHoverPly] = useState<number | null>(null)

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

  const game = query.data
  const moveCount = game?.moves.length ?? 0
  const currentPly = Math.min(
    chosenPly ?? (game ? resolvePly(plyTarget, game.moves) : 0),
    moveCount,
  )
  const goTo = (ply: number) => setChosenPly(Math.max(0, Math.min(moveCount, ply)))

  // Your errors (inaccuracy and worse), as the position before each one.
  const errorPlies = useMemo(
    () => (game ? [...new Set(game.moves.filter(isUserError).map((m) => beforeMove(m.ply)))] : []),
    [game],
  )
  const nextError = errorPlies.find((p) => p > currentPly)
  const prevError = [...errorPlies].reverse().find((p) => p < currentPly)

  // Keyboard navigation: arrows, Home/End, N/P for the next/previous error.
  useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey) return
      const el = e.target as HTMLElement | null
      if (el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.isContentEditable)) return
      const go = (ply: number) => setChosenPly(Math.max(0, Math.min(moveCount, ply)))
      if (e.key === 'ArrowLeft') go(currentPly - 1)
      else if (e.key === 'ArrowRight') go(currentPly + 1)
      else if (e.key === 'Home') go(0)
      else if (e.key === 'End') go(moveCount)
      else if ((e.key === 'n' || e.key === 'N') && nextError !== undefined) go(nextError)
      else if ((e.key === 'p' || e.key === 'P') && prevError !== undefined) go(prevError)
    }
    window.addEventListener('keydown', handler)
    return () => window.removeEventListener('keydown', handler)
  }, [currentPly, moveCount, nextError, prevError])

  // Board positions straight from the API (fen_before of the first move,
  // then fen_after of every move), so nothing is replayed here and a game
  // that doesn't start from the initial position shows correctly.
  const positions = useMemo(() => {
    if (!game || game.moves.length === 0) return ['start']
    const out: string[] = []
    const first = game.moves[0].fen_before
    out.push(first ? boardFen(first) : 'start')
    for (const m of game.moves) {
      out.push(m.fen_after ? boardFen(m.fen_after) : out[out.length - 1])
    }
    return out
  }, [game])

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
  // wrapper, w-full) and its height from `flex-1` of the definite-height
  // wrapper. Both are independent of boardSize, so the math doesn't get
  // stuck. We then subtract the known fixed chrome (right col + gaps + eval
  // bar; nav buttons + chart + gaps) to get the max square.
  //
  // Callback ref via useState so the effect re-runs when the grid actually
  // mounts (after the loading guard returns).
  const [gridEl, setGridEl] = useState<HTMLDivElement | null>(null)
  const [boardSize, setBoardSize] = useState(0)
  useEffect(() => {
    if (!gridEl) return
    const recompute = () => {
      // right col (340) + gap-4 (16) + eval bar (22) + gap-1 (4) = 382
      const maxW = gridEl.clientWidth - 382
      // nav buttons (28 + mt-1 4) + chart (80 + mt-1 4) = 116
      const maxH = gridEl.clientHeight - 116
      const dim = Math.min(maxW, maxH, 920)
      setBoardSize(Math.max(64, Math.floor(dim / 8) * 8))
    }
    recompute()
    const ro = new ResizeObserver(recompute)
    ro.observe(gridEl)
    return () => ro.disconnect()
  }, [gridEl])

  if (query.isLoading) return <p style={{ color: 'var(--text-secondary)' }}>Loading...</p>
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
        <Link to={backFrom ?? '/'} className="text-sm text-indigo-400 hover:text-indigo-300">
          ← Back
        </Link>
      </div>
    )
  }

  const currentFen = positions[currentPly] || 'start'
  const userIsWhite = game.user_color === 'white'
  const userAccuracy = userIsWhite ? game.accuracy.white : game.accuracy.black
  const oppAccuracy = userIsWhite ? game.accuracy.black : game.accuracy.white
  const backTo = backFrom ?? (hasHistory ? null : `/players/${game.player_id}/games`)

  const copyPgn = async () => {
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(game.pgn)
      } else {
        // Older WebView without the async clipboard API.
        const ta = document.createElement('textarea')
        ta.value = game.pgn
        ta.style.position = 'fixed'
        ta.style.opacity = '0'
        document.body.appendChild(ta)
        ta.select()
        const ok = document.execCommand('copy')
        document.body.removeChild(ta)
        if (!ok) throw new Error('copy failed')
      }
      setCopied('done')
    } catch {
      setCopied('failed')
    }
    setTimeout(() => setCopied('idle'), 2000)
  }
  const boardOrientation: 'white' | 'black' = userIsWhite ? 'white' : 'black'
  const currentMove = currentPly > 0 ? game.moves[currentPly - 1] : null

  // Best move for the *current* position to move from. moves[currentPly] is
  // the next move in the game, whose position_before is what's on the board.
  const nextMove: GameMove | null = currentPly < game.moves.length ? game.moves[currentPly] : null
  const bestUci = nextMove?.best_move_uci ?? null
  const bestArrow = bestUci && bestUci.length >= 4
    ? [{ startSquare: bestUci.slice(0, 2), endSquare: bestUci.slice(2, 4), color: 'rgba(34, 197, 94, 0.75)' }]
    : []
  // The engine's line from this position, converted to SAN by the backend.
  const bestLine = nextMove?.best_line_san ?? []
  const bestSan = bestLine[0] ?? null
  const playedMatchesBest = bestUci != null && nextMove != null && nextMove.uci === bestUci

  // Who's to move at the displayed position (from the FEN; the ply parity
  // is the fallback), and whether the game is over here.
  const gameOver = currentPly === game.moves.length
  const fenSide = currentFen.split(' ')[1]
  const whiteToMove = fenSide ? fenSide === 'w' : currentPly % 2 === 0
  const topPlayer = userIsWhite
    ? { name: game.black_username, rating: game.black_rating, color: 'black' as const, isUser: false }
    : { name: game.white_username, rating: game.white_rating, color: 'white' as const, isUser: false }
  const bottomPlayer = userIsWhite
    ? { name: game.white_username, rating: game.white_rating, color: 'white' as const, isUser: true }
    : { name: game.black_username, rating: game.black_rating, color: 'black' as const, isUser: true }
  const topToMove = !gameOver && ((topPlayer.color === 'white') === whiteToMove)
  const bottomToMove = !gameOver && ((bottomPlayer.color === 'white') === whiteToMove)

  return (
    // Page wrapper sized to exactly (viewport - nav 52 - main py-6 = 100px).
    // The grid below flex-fills the remaining space, so we don't depend on a
    // magic deduction that has to stay in sync with the header chrome — when
    // the meta bar's height drifts by a few px, no scrollbar appears.
    <div className="lg:h-[calc(100vh-100px)] flex flex-col">
      {/* Game meta header — back button is inline so we don't burn a whole
          row on a single 36px link. Width capped on lg+ to (boardSize + 26 left
          col + 16 gap + 340 right col) so its right edge lands on the move-
          list's right edge instead of stretching to the full max-w-7xl page
          width. */}
      <div
        className="bg-[#16162a] border border-gray-700 rounded-lg px-3 py-1.5 mb-2 flex items-center gap-3 text-sm lg:max-w-[var(--top-bar-w)]"
        style={{ '--top-bar-w': boardSize > 0 ? `${boardSize + 382}px` : 'none' } as React.CSSProperties}
      >
        {backTo ? (
          <Link
            to={backTo}
            className="inline-flex items-center gap-1 hover:text-indigo-400 transition-colors whitespace-nowrap"
            style={{ color: 'var(--text-secondary)' }}
          >
            ← Back
          </Link>
        ) : (
          <button
            onClick={() => navigate(-1)}
            className="inline-flex items-center gap-1 hover:text-indigo-400 transition-colors whitespace-nowrap"
            style={{ color: 'var(--text-secondary)' }}
          >
            ← Back
          </button>
        )}
        <span style={{ color: 'var(--text-muted)' }}>&middot;</span>
        <div className="flex items-center gap-2 flex-1 min-w-0" style={{ color: 'var(--text-secondary)' }}>
          <span className="truncate">{game.opening_name || game.eco || 'Unknown opening'}</span>
          <span style={{ color: 'var(--text-muted)' }}>&middot;</span>
          <span className="whitespace-nowrap">{game.time_class} {game.time_control}</span>
          <span style={{ color: 'var(--text-muted)' }}>&middot;</span>
          <span className="whitespace-nowrap">{new Date(game.played_at).toLocaleDateString()}</span>
        </div>
        <span className={`px-2 py-0.5 rounded text-sm font-medium whitespace-nowrap ${
          game.user_result === 'win' ? 'bg-green-900/50 text-green-400'
          : game.user_result === 'loss' ? 'bg-red-900/50 text-red-400'
          : 'bg-gray-700/50 text-gray-400'
        }`}>
          {game.result} &middot; {game.user_result === 'win' ? 'You won' : game.user_result === 'loss' ? 'You lost' : 'Draw'}
        </span>
        {game.pgn && (
          <button
            onClick={copyPgn}
            className="px-2 py-0.5 rounded border border-gray-600 text-xs whitespace-nowrap hover:border-indigo-500 transition-colors"
            style={{ color: copied === 'failed' ? '#f87171' : 'var(--text-secondary)' }}
            title="Copy this game's PGN to the clipboard"
          >
            {copied === 'done' ? 'Copied ✓' : copied === 'failed' ? 'Copy failed' : 'Copy PGN'}
          </button>
        )}
      </div>

      {/* Left grid column is pinned to (boardSize + 26) on lg+ via the
          --board-col CSS variable: that's exactly eval-bar (22) + gap-1 (4) +
          board, so the right column hugs the board with just the gap-4 (16px)
          between them. Falls back to 1fr until boardSize is measured, and the
          mobile single-column layout is unaffected (grid-cols-1 still wins).
          flex-1 min-h-0 lets the grid claim the remaining viewport height.
          grid-rows-1 (= minmax(0, 1fr)) makes the single row fill that height
          rather than auto-sizing to right-column content — which is what
          enables the move list's flex-1 + overflow-y-auto to scroll inside
          a bounded right column. */}
      <div
        ref={setGridEl}
        className="grid grid-cols-1 lg:grid-cols-[var(--board-col)_340px] gap-4 lg:flex-1 lg:min-h-0 lg:grid-rows-1"
        style={{ '--board-col': boardSize > 0 ? `${boardSize + 26}px` : '1fr' } as React.CSSProperties}
      >
        {/* Left: board + nav + eval graph. Player strips moved to the right
            column so the board can claim the full vertical space here. */}
        <div className="flex flex-col min-h-0">
          <div className="flex gap-1 flex-1 min-h-0 justify-start">
            <EvalBar cp={currentMove?.eval_after_cp ?? null} flipped={boardOrientation === 'black'} />

            {/* Board slot: inner div is sized to the nearest multiple of 8
                pixels so the chessboard's 1fr×8 grid never falls on a
                sub-pixel boundary (which produces white hairline gaps between
                squares). `justify-start` sits the board flush against the
                eval bar; sizing is computed from the parent grid container
                (see boardSize effect above) so the slot itself doesn't have
                to be measured. */}
            <div
              className="flex-1 max-w-[920px] flex items-center justify-start"
              style={{ height: '100%', minHeight: 0 }}
            >
              {boardSize > 0 && (
                <div style={{ width: boardSize, height: boardSize }}>
                  <Chessboard options={{
                    position: currentFen,
                    boardOrientation: boardOrientation,
                    allowDragging: false,
                    arrows: bestArrow,
                  }} />
                </div>
              )}
            </div>
          </div>

          {/* Navigation buttons */}
          <div className="flex items-center justify-center gap-1.5 mt-1">
            <NavBtn
              onClick={() => prevError !== undefined && goTo(prevError)}
              label="⟨!"
              title="Previous error of yours (P)"
              disabled={prevError === undefined}
            />
            <NavBtn onClick={() => goTo(0)} label="⟨⟨" title="Jump to start (Home)" />
            <NavBtn onClick={() => goTo(currentPly - 1)} label="⟨" title="Previous move (←)" />
            <span className="text-xs px-2 font-mono min-w-[64px] text-center" style={{ color: 'var(--text-secondary)' }}>
              {currentPly > 0 ? `${Math.ceil(currentPly / 2)}.${currentPly % 2 === 1 ? '..' : ''}` : 'Start'}
            </span>
            <NavBtn onClick={() => goTo(currentPly + 1)} label="⟩" title="Next move (→)" />
            <NavBtn onClick={() => goTo(moveCount)} label="⟩⟩" title="Jump to end (End)" />
            <NavBtn
              onClick={() => nextError !== undefined && goTo(nextError)}
              label="!⟩"
              title="Next error of yours: inaccuracy or worse (N)"
              disabled={nextError === undefined}
            />
          </div>

          {/* Eval graph — width pinned to (eval-bar 22 + gap-1 4 + boardSize)
              so its left edge lines up with the eval bar above and its right
              edge stops at the board's right edge. No internal padding so the
              plot area fills the row edge-to-edge (plus the chart's own 4px
              margin, which keeps the leftmost/rightmost dots from clipping). */}
          <div
            // Suppress the black focus ring that browsers draw on the chart's
            // internal SVG / surface after a click. The chart is purely a
            // visual surface; we don't want a keyboard-focus indicator.
            className="rounded-lg mt-1 relative overflow-hidden focus:outline-none [&_*]:focus:outline-none [&_*]:outline-none"
            tabIndex={-1}
            style={{
              height: 80,
              background: '#475569',
              width: boardSize > 0 ? boardSize + 26 : '100%',
            }}
          >
            <ResponsiveContainer width="100%" height="100%">
              <AreaChart data={evalData} margin={{ top: 4, right: 4, left: 4, bottom: 4 }}
                onClick={(e) => {
                  if (e?.activeLabel != null) goTo(Math.round(Number(e.activeLabel)))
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
                <ReferenceLine y={0} stroke="#e2e8f0" strokeWidth={1} strokeOpacity={0.5} />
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
                  fill="#f8fafc"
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
                  fill="#020617"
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
                  stroke="#94a3b8"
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
                  <ReferenceLine x={hoverPly} stroke="#818cf8" strokeWidth={1} strokeOpacity={0.5} ifOverflow="hidden" />
                )}
                {/* Current-ply cursor */}
                {currentPly >= 1 && (
                  <ReferenceLine x={currentPly} stroke="#818cf8" strokeWidth={1.5} ifOverflow="hidden" />
                )}
                {/* Blunder / mistake / miss / inaccuracy markers */}
                {errorDots.map((d, i) => (
                  <ReferenceDot
                    key={`err-${i}`}
                    x={d.ply}
                    y={d.eval}
                    r={3.5}
                    fill={CLASS_COLORS[d.classification]}
                    stroke="#1f2937"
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
        <div className="flex flex-col gap-3 min-h-0">
          {/* Player strips at the top so the names sit beside the board
              instead of above/below it. Opponent first, then the user, so
              the column reads top-to-bottom like a scoresheet. */}
          <PlayerStrip {...topPlayer} toMove={topToMove} />
          <PlayerStrip {...bottomPlayer} toMove={bottomToMove} />

          {/* Accuracy & classification summary */}
          <div className="bg-[#16162a] border border-gray-700 rounded-lg p-4">
            <div className="text-center mb-3">
              {userAccuracy != null ? (
                <>
                  <div className="text-3xl font-bold text-indigo-400">{userAccuracy}%</div>
                  <div className="text-xs inline-flex items-center gap-1" style={{ color: 'var(--text-muted)' }}>
                    Accuracy
                    <InfoTip label="How accuracy is calculated">
                      <strong>Accuracy</strong> = mean per-move accuracy across your moves.
                      Each move is scored 0-100 by how much it dropped your win probability
                      versus the engine's best line (Lichess/chess.com formula). Mate scores
                      are clamped so one missed mate can't tank the whole game.
                    </InfoTip>
                  </div>
                  {oppAccuracy != null && (
                    <div className="text-xs mt-0.5" style={{ color: 'var(--text-muted)' }}>
                      Opponent: {oppAccuracy}%
                    </div>
                  )}
                </>
              ) : (
                <div className="text-sm" style={{ color: 'var(--text-muted)' }}>Not yet analyzed</div>
              )}
            </div>
            <div className="flex items-center justify-between mb-1">
              <span className="text-[11px] uppercase tracking-wide" style={{ color: 'var(--text-muted)' }}>
                Move classifications
              </span>
              <InfoTip label="Move classification definitions" wide align="right">
                <div className="space-y-1.5">
                  {(['best', 'good', 'inaccuracy', 'mistake', 'miss', 'blunder'] as const).map((cls) => (
                    <div key={cls} className="flex gap-2">
                      <span
                        className="font-bold capitalize whitespace-nowrap"
                        style={{ color: CLASS_COLORS[cls], minWidth: 70 }}
                      >
                        {CLASS_ICONS[cls]} {cls}
                      </span>
                      <span className="text-[11px]" style={{ color: 'var(--text-secondary)' }}>
                        {CLASS_DESCRIPTIONS[cls]}
                      </span>
                    </div>
                  ))}
                </div>
              </InfoTip>
            </div>
            <div className="grid grid-cols-3 gap-x-2 gap-y-1.5 text-center text-xs">
              {(
                ['best', 'good', 'inaccuracy', 'mistake', 'miss', 'blunder'] as const
              ).map((cls) => (
                <div key={cls}>
                  <div className="font-bold text-lg leading-tight" style={{ color: CLASS_COLORS[cls] }}>
                    {classCounts[cls] || 0}
                  </div>
                  <div className="capitalize" style={{ color: 'var(--text-muted)' }}>
                    {cls}
                  </div>
                </div>
              ))}
            </div>
          </div>

          {/* Current move info */}
          {currentMove && (
            <div className="bg-[#16162a] border border-gray-700 rounded-lg p-3">
              <div className="flex items-center justify-between">
                <span className="font-mono text-white">
                  {Math.ceil(currentMove.ply / 2)}{currentMove.ply % 2 === 1 ? '.' : '...'} {currentMove.san}
                </span>
                {currentMove.classification && (
                  <span className="px-2 py-0.5 rounded text-xs font-bold"
                    style={{ color: CLASS_COLORS[currentMove.classification], border: `1px solid ${CLASS_COLORS[currentMove.classification]}40` }}>
                    {CLASS_ICONS[currentMove.classification]} {currentMove.classification}
                  </span>
                )}
              </div>
              <div className="mt-1 text-xs" style={{ color: 'var(--text-muted)' }}>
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

          {/* Engine's best move and main line from the current position,
              and what was played instead */}
          {bestSan && nextMove && (
            <div className="bg-[#16162a] border border-gray-700 rounded-lg p-3">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <span
                    className="inline-block rounded-sm"
                    style={{ width: 10, height: 10, background: 'rgba(34, 197, 94, 0.85)' }}
                    aria-hidden
                  />
                  <span className="text-xs" style={{ color: 'var(--text-muted)' }}>
                    {whiteToMove ? 'White' : 'Black'} to play &mdash; engine suggests
                  </span>
                </div>
                <span className="font-mono text-sm text-green-400">
                  {bestSan}{playedMatchesBest ? ' ✓' : ''}
                </span>
              </div>
              {bestLine.length > 1 && (
                <div className="mt-1 font-mono text-xs" style={{ color: 'var(--text-secondary)' }} title="Engine main line">
                  {numberedLine(bestLine, nextMove.ply)}
                </div>
              )}
              {!playedMatchesBest && (
                <div className="mt-1 text-xs" style={{ color: 'var(--text-muted)' }}>
                  Played:{' '}
                  <span
                    className="font-mono"
                    style={{
                      color: nextMove.is_user_move && nextMove.classification
                        ? CLASS_COLORS[nextMove.classification]
                        : 'var(--text-secondary)',
                    }}
                  >
                    {nextMove.san}
                  </span>
                  {nextMove.is_user_move && nextMove.classification && isUserError(nextMove) && (
                    <span> ({nextMove.classification}{nextMove.cp_loss ? `, −${(nextMove.cp_loss / 100).toFixed(2)}` : ''})</span>
                  )}
                </div>
              )}
            </div>
          )}

          {/* Move list — `flex-1 min-h-0` fills the remaining height of the
              right column. Since the parent grid row is height-capped above,
              this naturally ends exactly where the eval chart ends on the
              left. */}
          <div className="bg-[#16162a] border border-gray-700 rounded-lg p-3 overflow-y-auto flex-1 min-h-0">
            <div className="grid grid-cols-[32px_1fr_1fr] gap-y-0.5 text-sm">
              {game.moves.reduce<Array<{ num: number; white?: typeof game.moves[0]; black?: typeof game.moves[0] }>>(
                (acc, move) => {
                  if (move.ply % 2 === 1) acc.push({ num: Math.ceil(move.ply / 2), white: move })
                  else if (acc.length > 0) acc[acc.length - 1].black = move
                  return acc
                }, []
              ).map((row) => (
                <MoveRow key={row.num} num={row.num} white={row.white} black={row.black}
                  currentPly={currentPly} onSelect={goTo} />
              ))}
            </div>
          </div>
        </div>
      </div>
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
      className="w-7 h-7 rounded flex items-center justify-center bg-[#16162a] border border-gray-600 hover:bg-gray-700 text-xs transition-colors disabled:opacity-40 disabled:hover:bg-[#16162a]"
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
    <div className="flex items-center gap-2 px-3 py-2 bg-[#16162a] border border-gray-700 rounded">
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
        <span className="ml-auto text-xs font-medium" style={{ color: '#22c55e' }}>
          ● to move
        </span>
      )}
    </div>
  )
}

function MoveRow({ num, white, black, currentPly, onSelect }: {
  num: number
  white?: { ply: number; san: string; classification: string | null; is_user_move: boolean }
  black?: { ply: number; san: string; classification: string | null; is_user_move: boolean }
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
  move: { san: string; classification: string | null; is_user_move: boolean }
  isActive: boolean
  onClick: () => void
}) {
  const color = move.is_user_move && move.classification ? CLASS_COLORS[move.classification] : undefined
  return (
    <button onClick={onClick}
      className={`text-left px-1.5 py-0.5 rounded cursor-pointer text-sm ${isActive ? 'bg-indigo-600/30' : 'hover:bg-gray-700/50'}`}
      style={{ color: color || 'var(--text-primary)' }}>
      {move.is_user_move && move.classification && move.classification !== 'best' && move.classification !== 'good' && (
        <span className="text-[10px] mr-0.5">{CLASS_ICONS[move.classification]}</span>
      )}
      {move.san}
    </button>
  )
}

function EvalBar({ cp, flipped }: { cp: number | null; flipped: boolean }) {
  // Lichess-style: the dark background represents black's share; an absolutely
  // positioned white block fills from the white player's side. Using absolute
  // positioning rather than a flex column avoids the percentage-height collapse
  // that left the white half invisible inside a flex parent with no resolved
  // intrinsic height.
  const whitePct = cp == null
    ? 50
    : Math.max(2, Math.min(98, 50 + 50 * (2 / (1 + Math.exp(-0.00368208 * Math.max(-1500, Math.min(1500, cp)))) - 1)))
  const evalText = cp == null
    ? null
    : Math.abs(cp) >= 1000
      ? `${cp > 0 ? '+' : '−'}${(Math.abs(cp) / 100).toFixed(0)}`
      : `${cp > 0 ? '+' : cp < 0 ? '−' : ''}${(Math.abs(cp) / 100).toFixed(1)}`
  // The number sits at the bar's vertical midpoint and flips its colour based
  // on whichever side currently covers the centre line — so it's always
  // contrast-readable, no matter the orientation.
  const middleIsWhite = whitePct > 50
  return (
    <div
      className="rounded overflow-hidden relative flex-shrink-0 self-stretch"
      style={{ width: 22, background: '#1f2937' }}
    >
      {/* White block anchored to white's side of the board */}
      <div
        className="absolute left-0 right-0 transition-all duration-300"
        style={{
          height: `${whitePct}%`,
          background: '#f1f5f9',
          ...(flipped ? { top: 0 } : { bottom: 0 }),
        }}
      />
      {/* Midline at 50% as an "equal" reference */}
      <div
        className="absolute left-0 right-0 pointer-events-none"
        style={{ top: '50%', height: 1, background: 'rgba(0,0,0,0.35)' }}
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
