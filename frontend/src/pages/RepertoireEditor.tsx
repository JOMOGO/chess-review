import { useMemo, useState, type CSSProperties } from 'react'
import { Chessboard } from 'react-chessboard'
import type { PieceDropHandlerArgs, SquareHandlerArgs } from 'react-chessboard'
import { Chess } from 'chess.js'
import type { Move, Square } from 'chess.js'
import type { RepertoireColor, RepertoireEntry } from '../api/client'
import { fenKey, makeMove, uciMove } from '../lib/chessMoves'
import { boardColor } from '../lib/palette'
import { START_FEN, moveUci, playLine, plyLabel } from '../lib/repertoire'

// The repertoire's board: play moves from the initial position (drag, or
// click a piece and then its square). A move of your colour sets it as your
// repertoire move in that position (asking first when another move is set
// there); a move of the opponent only goes on. The line played is in the
// URL (?line=e2e4,e7e5&at=2) so Back and a reload keep it.

// Board tints, as on the Practice page and in the game review (the
// screenshot script recognises the target marks).
const LAST_MOVE_TINT = 'rgba(234, 179, 8, 0.22)'
const SELECTED_TINT = 'rgba(129, 140, 248, 0.45)'
const TARGET_RING = 'inset 0 0 0 4px rgba(129, 140, 248, 0.55)'
const TARGET_DOT = 'radial-gradient(circle, rgba(129,140,248,0.55) 20%, transparent 22%)'

const FOCUS =
  'focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--focus-ring)]'
const EDITOR_BUTTON = `px-2.5 py-1 rounded border text-sm transition-colors hover:border-indigo-500 disabled:opacity-50 disabled:hover:border-[var(--border)] ${FOCUS}`
const EDITOR_BUTTON_STYLE = { borderColor: 'var(--border)', color: 'var(--text-secondary)', background: 'var(--bg-card)' }

export default function RepertoireEditor({
  color,
  entries,
  line,
  at,
  onNavigate,
  onSet,
  onRemove,
  busy,
  announce,
}: {
  color: RepertoireColor
  /** The colour's entries by position (fen_key). */
  entries: Map<string, RepertoireEntry>
  /** The line played, as UCI moves, and how many of them are on the board. */
  line: string[]
  at: number
  onNavigate: (line: string[], at: number) => void
  /** Store `uci` as your move at the position `fen`; resolves once saved. */
  onSet: (fen: string, uci: string, label: string) => Promise<boolean>
  onRemove: (entry: RepertoireEntry, label: string) => void
  busy: boolean
  announce: (text: string) => void
}) {
  const plies = useMemo(() => playLine(line), [line])
  const cursor = Math.min(at, plies.length)
  const fen = cursor === 0 ? START_FEN : plies[cursor - 1].fen
  const key = fenKey(fen)
  const toMove: RepertoireColor = fen.split(' ')[1] === 'w' ? 'white' : 'black'
  const mine = toMove === color
  const entry = mine ? entries.get(key) : undefined
  const intended = entry ? uciMove(fen, entry.move_uci) : null
  const [selected, setSelected] = useState<string | null>(null)
  // A move of yours where another one is set: waits for "Replace".
  const [pendingMove, setPending] = useState<{ move: Move; fen: string } | null>(null)
  // Only for the position on the board (the line can change from outside).
  const pending = pendingMove && pendingMove.fen === fen ? pendingMove : null

  // Opponent replies that lead to a position of your repertoire.
  const covered = useMemo(() => {
    if (mine) return []
    const c = new Chess(fen)
    return c.moves({ verbose: true }).filter((m) => entries.has(fenKey(m.after)))
  }, [fen, mine, entries])

  const go = (move: Move) => {
    const uci = moveUci(move)
    if (line[cursor] === uci) onNavigate(line, cursor + 1)
    else onNavigate([...line.slice(0, cursor), uci], cursor + 1)
    setSelected(null)
  }

  const play = (move: Move) => {
    setPending(null)
    if (!mine) {
      go(move)
      return
    }
    const label = plyLabel(cursor + 1, move.san)
    if (intended && intended.lan === move.lan) {
      announce(`${label}: your repertoire move.`)
      go(move)
      return
    }
    if (entry) {
      setPending({ move, fen })
      announce(`Your repertoire has ${plyLabel(cursor + 1, entry.san)} here. Replace it with ${move.san}?`)
      setSelected(null)
      return
    }
    void onSet(fen, moveUci(move), label).then((ok) => { if (ok) go(move) })
  }

  const tryMove = (from: string, to: string): boolean => {
    if (busy) return false
    const move = makeMove(fen, from, to)
    if (!move) return false
    play(move)
    return true
  }
  const onPieceDrop = ({ sourceSquare, targetSquare }: PieceDropHandlerArgs): boolean => {
    if (!targetSquare) return false
    return tryMove(sourceSquare, targetSquare)
  }
  const onSquareClick = ({ square, piece }: SquareHandlerArgs) => {
    if (selected && selected !== square && tryMove(selected, square)) return
    setSelected(piece && square !== selected ? square : null)
  }

  const squareStyles: Record<string, CSSProperties> = {}
  const addStyle = (square: string, style: CSSProperties) => {
    squareStyles[square] = { ...squareStyles[square], ...style }
  }
  if (cursor > 0) {
    addStyle(plies[cursor - 1].from, { background: LAST_MOVE_TINT })
    addStyle(plies[cursor - 1].to, { background: LAST_MOVE_TINT })
  }
  if (selected) {
    addStyle(selected, { background: SELECTED_TINT })
    try {
      const c = new Chess(fen)
      for (const m of c.moves({ square: selected as Square, verbose: true })) {
        addStyle(m.to, c.get(m.to as Square) ? { boxShadow: TARGET_RING } : { background: TARGET_DOT })
      }
    } catch {
      // an impossible selection: no marks
    }
  }
  const arrows = intended
    ? [{ startSquare: intended.from, endSquare: intended.to, color: boardColor('arrow-best') }]
    : []

  const step = (n: number) => {
    setPending(null)
    setSelected(null)
    onNavigate(line, Math.max(0, Math.min(plies.length, cursor + n)))
  }

  return (
    <div className="@container min-w-0">
      <div className="w-full max-w-[min(100%,28rem,70vh)] mx-auto aspect-square">
        <Chessboard options={{
          position: fen,
          boardOrientation: color,
          allowDragging: !busy,
          onPieceDrop,
          onSquareClick,
          squareStyles,
          arrows,
        }} />
      </div>

      <div className="flex flex-wrap items-center justify-center gap-2 mt-2">
        <button type="button" onClick={() => { setPending(null); setSelected(null); onNavigate([], 0) }}
          disabled={line.length === 0} className={EDITOR_BUTTON} style={EDITOR_BUTTON_STYLE}
          aria-label="Reset the board to the initial position" title="Reset to the initial position">
          <span aria-hidden>⏮</span> Reset
        </button>
        <button type="button" onClick={() => step(-1)} disabled={cursor === 0}
          className={EDITOR_BUTTON} style={EDITOR_BUTTON_STYLE}
          aria-label="Back one move" title="Back one move">
          <span aria-hidden>◀</span>
        </button>
        <button type="button" onClick={() => step(1)} disabled={cursor >= plies.length}
          className={EDITOR_BUTTON} style={EDITOR_BUTTON_STYLE}
          aria-label="Forward one move" title="Forward one move">
          <span aria-hidden>▶</span>
        </button>
      </div>

      {/* The line played, numbered; a move jumps to the position after it. */}
      <ol className="mt-2 flex flex-wrap gap-x-1 gap-y-0.5 text-sm font-mono" aria-label="The line on the board">
        <li>
          <button type="button" onClick={() => step(-cursor)} aria-current={cursor === 0 ? 'step' : undefined}
            className={`rounded px-1 ${FOCUS} ${cursor === 0 ? 'font-semibold' : ''}`}
            style={{ color: cursor === 0 ? 'var(--text-primary)' : 'var(--text-muted)', background: cursor === 0 ? 'var(--bg-hover)' : undefined }}>
            Start
          </button>
        </li>
        {plies.map((p, i) => {
          const current = i + 1 === cursor
          return (
            <li key={i}>
              <button type="button" onClick={() => step(i + 1 - cursor)}
                aria-current={current ? 'step' : undefined}
                className={`rounded px-1 ${FOCUS} ${current ? 'font-semibold' : ''}`}
                style={{
                  color: i < cursor ? 'var(--text-primary)' : 'var(--text-muted)',
                  background: current ? 'var(--bg-hover)' : undefined,
                }}>
                {i % 2 === 0 ? `${i / 2 + 1}. ${p.san}` : p.san}
              </button>
            </li>
          )
        })}
      </ol>

      <div className="mt-2 text-sm space-y-2" style={{ color: 'var(--text-secondary)' }}>
        {pending ? (
          <div role="group" aria-label="Replace your repertoire move"
            className="rounded border p-2" style={{ borderColor: 'var(--warning)' }}>
            <p style={{ color: 'var(--text-primary)' }}>
              Your repertoire has <span className="font-mono">{plyLabel(cursor + 1, entry?.san ?? '')}</span> here.
              Replace it with <span className="font-mono">{pending.move.san}</span>?
            </p>
            <div className="mt-1.5 flex flex-wrap gap-2">
              <button type="button" disabled={busy} className={EDITOR_BUTTON} style={EDITOR_BUTTON_STYLE}
                onClick={() => {
                  const { move, fen: at0 } = pending
                  void onSet(at0, moveUci(move), plyLabel(cursor + 1, move.san)).then((ok) => {
                    if (ok) { setPending(null); go(move) }
                  })
                }}>
                Replace with {pending.move.san}
              </button>
              <button type="button" disabled={busy} className={EDITOR_BUTTON} style={EDITOR_BUTTON_STYLE}
                onClick={() => { setPending(null); announce(`Kept ${entry?.san ?? 'your move'}.`) }}>
                Keep {entry?.san}
              </button>
            </div>
          </div>
        ) : mine ? (
          entry ? (
            <div className="flex flex-wrap items-center gap-2">
              <span>
                Your move here: <span className="font-mono font-semibold" style={{ color: 'var(--text-primary)' }}>
                  <span aria-hidden>★ </span>{plyLabel(cursor + 1, entry.san)}
                </span>
              </span>
              {intended && (
                <button type="button" className={EDITOR_BUTTON} style={EDITOR_BUTTON_STYLE}
                  onClick={() => go(intended)}>
                  Play it
                </button>
              )}
              <button type="button" disabled={busy} className={EDITOR_BUTTON} style={EDITOR_BUTTON_STYLE}
                aria-label={`Remove ${plyLabel(cursor + 1, entry.san)} from your repertoire`}
                onClick={() => onRemove(entry, plyLabel(cursor + 1, entry.san))}>
                Remove
              </button>
            </div>
          ) : (
            <p>No move of yours here yet: play one on the board to add it to your repertoire.</p>
          )
        ) : (
          <div>
            <p>
              {color === 'white' ? 'Black' : 'White'} to move: play a reply to go on.
              {covered.length > 0 ? ' Replies your repertoire answers:' : ' Your repertoire answers no reply here yet.'}
            </p>
            {covered.length > 0 && (
              <div className="mt-1 flex flex-wrap gap-1.5">
                {covered.map((m) => (
                  <button key={m.lan} type="button" onClick={() => play(m)}
                    className={`${EDITOR_BUTTON} font-mono`} style={EDITOR_BUTTON_STYLE}
                    aria-label={`Play ${plyLabel(cursor + 1, m.san)}`}>
                    {m.san}
                  </button>
                ))}
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  )
}
