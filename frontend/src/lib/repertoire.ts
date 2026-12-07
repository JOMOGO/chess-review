import { Chess } from 'chess.js'
import type { Move } from 'chess.js'
import type { RepertoireEntry, RepertoireTally } from '../api/client'
import { uciMove } from './chessMoves'

// Helpers of the repertoire view and its board (pages/Repertoire.tsx,
// pages/RepertoireEditor.tsx). The rules (lines, the report) are in the
// backend's analytics/repertoire.py.

export const START_FEN = new Chess().fen()

export interface Ply {
  san: string
  uci: string
  from: string
  to: string
  /** The position after the move. */
  fen: string
}

export function moveUci(move: Move): string {
  return move.from + move.to + (move.promotion ?? '')
}

/** The moves of a UCI line from the start, up to the first that is not legal. */
export function playLine(ucis: string[]): Ply[] {
  const out: Ply[] = []
  let fen = START_FEN
  for (const uci of ucis) {
    const move = uciMove(fen, uci)
    if (!move) break
    out.push({ san: move.san, uci: moveUci(move), from: move.from, to: move.to, fen: move.after })
    fen = move.after
  }
  return out
}

/** A SAN line from the start as UCI moves (up to the first that is not legal). */
export function sansToUcis(sans: string[]): string[] {
  const c = new Chess()
  const out: string[] = []
  for (const san of sans) {
    try {
      out.push(moveUci(c.move(san)))
    } catch {
      break
    }
  }
  return out
}

/** "1. e4", "1... e5" for the move at `ply` (1-based). */
export function plyLabel(ply: number, san: string): string {
  const number = Math.ceil(ply / 2)
  return `${number}${ply % 2 === 1 ? '.' : '...'} ${san}`
}

/**
 * An entry as it reads in its line: the opponent's move that leads to it
 * (when there is one) and your move, numbered ("1. e4", "1... e5 2. Nf3",
 * "1. d4 Nf6"). An entry that does not connect to the start is just your
 * move.
 */
export function entryLabel(entry: RepertoireEntry): { before: string | null; mine: string } {
  if (entry.ply === null || entry.path === null) return { before: null, mine: entry.san }
  const ply = entry.ply
  const mine = ply % 2 === 1 ? plyLabel(ply, entry.san) : entry.san
  if (entry.path.length === 0) return { before: null, mine }
  const opp = entry.path[entry.path.length - 1]
  const before = ply % 2 === 0 ? `${Math.ceil((ply - 1) / 2)}. ${opp}` : plyLabel(ply - 1, opp)
  return { before, mine: ply % 2 === 0 ? entry.san : mine }
}

/** The whole label of an entry as one string ("1... e5 2. Nf3"). */
export function entryText(entry: RepertoireEntry): string {
  const { before, mine } = entryLabel(entry)
  return before ? `${before} ${mine}` : mine
}

/** "58%" for a score rate; "no result" without a decided game. */
export function scorePercent(t: RepertoireTally): string {
  return t.score_rate === null ? 'no result' : `${Math.round(t.score_rate * 100)}%`
}

/** "n of m (p%)": a share always with its counts. */
export function shareText(n: number, of: number): string {
  if (of === 0) return `${n.toLocaleString()} of 0`
  return `${n.toLocaleString()} of ${of.toLocaleString()} (${Math.round((n / of) * 100)}%)`
}
