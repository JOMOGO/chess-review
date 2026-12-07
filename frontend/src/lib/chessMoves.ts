import { Chess } from 'chess.js'
import type { Move, Square } from 'chess.js'

// Moves on the practice board: from two squares (a drag or two clicks), from
// a stored UCI move, and from text the user types. Pure functions over
// chess.js, so they can be checked without the page.

/** A move on the board, auto-queening a pawn that reaches the last rank
 * unless `promo` names the piece; null when it is not legal. Castling can
 * also be given as the king taking its own rook ("e1h1"), as the Lichess
 * cloud writes it and as some boards let you drag it. */
export function makeMove(fen: string, from: string, to: string, promo?: string): Move | null {
  try {
    const c = new Chess(fen)
    const piece = c.get(from as Square)
    const target = c.get(to as Square)
    if (piece?.type === 'k' && target?.type === 'r' && target.color === piece.color) {
      if (promo) return null
      const flag = to.charCodeAt(0) > from.charCodeAt(0) ? 'k' : 'q'
      const castle = c.moves({ square: from as Square, verbose: true }).find((m) => m.flags.includes(flag))
      return castle ? c.move(castle.san) : null
    }
    const promoting = piece?.type === 'p' && (to.endsWith('8') || to.endsWith('1'))
    // A promotion piece only goes with a pawn reaching the last rank.
    if (promo && !promoting) return null
    const promotion = promoting ? (promo ?? 'q') : undefined
    return c.move({ from, to, promotion })
  } catch {
    return null
  }
}

/** The legal move a UCI string stands for in `fen` (castling in either
 * notation); null when it is not legal there. */
export function uciMove(fen: string, uci: string): Move | null {
  const m = /^([a-h][1-8])([a-h][1-8])([qrbn])?$/.exec(uci)
  return m ? makeMove(fen, m[1], m[2], m[3]) : null
}

export type TypedMove =
  | { move: Move }
  /** empty: nothing typed; unreadable: not written as a move;
   * illegal: a move, but not one that can be played here. */
  | { error: 'empty' | 'unreadable' | 'illegal' }

// Two squares, as UCI or long algebraic: "g1f3", "e7e8n", "Ng1-f3",
// "e7-e8=N", "e1h1" (castling as the king onto its rook).
const LONG_MOVE = /^([KQRBNP])?([a-h][1-8])[-x]?([a-h][1-8])=?([QRBNqrbn])?$/
// Standard algebraic notation, without check marks and comments: "Nf3",
// "Nbd2", "exd5", "ed5", "e8=N", "e8N", "O-O".
const SAN_MOVE = /^(?:O-O-O|O-O|[KQRBN][a-h]?[1-8]?x?[a-h][1-8]|[a-h](?:x?[a-h])?[1-8](?:=?[QRBN])?)$/
// A pawn reaching the last rank without a piece named: "e8", "exd1".
const BARE_PROMOTION = /^[a-h](?:x?[a-h])?[18]$/

/** A typed move, in SAN ("Nf3", "exd5", "O-O", "0-0", "e8=N", "e8N") or
 * UCI ("g1f3", "e7e8n", also "e1h1" for castling), with optional check
 * marks, "!" and "?" and a move number in front ("12. Nf3", "12... Nc6").
 * A pawn move to the last rank without a piece becomes a queen, as on the
 * board; any other piece has to be named. Only the whole text counts: junk
 * around a move makes it unreadable. */
export function parseTypedMove(fen: string, raw: string): TypedMove {
  let text = raw.trim()
  if (!text) return { error: 'empty' }
  text = text
    .replace(/^\d+\s*\.+\s*/, '')
    .replace(/[+#!?]+$/, '')
    .replace(/^[0oO]-[0oO]-[0oO]$/, 'O-O-O')
    .replace(/^[0oO]-[0oO]$/, 'O-O')
  // A piece letter typed in lower case ("nf3"); "b" is also a file, so a
  // lower-case "b" stays a pawn when that reads as a move.
  if (/^[kqrn][a-h1-8x]/.test(text)) text = text[0].toUpperCase() + text.slice(1)

  const long = LONG_MOVE.exec(text)
  if (long) {
    const [, pieceLetter, from, to, promo] = long
    const move = makeMove(fen, from, to, promo?.toLowerCase())
    if (!move || (pieceLetter && pieceLetter.toLowerCase() !== move.piece)) return { error: 'illegal' }
    return { move }
  }

  // The promotion piece in upper case, as chess.js writes it ("e8=n"), and
  // the "x" of a pawn capture written without it ("ed5"; chess.js would read
  // the "b" of "bc3" as a bishop).
  const san = text
    .replace(/^([a-h](?:x?[a-h])?[18]=?)([qrbn])$/, (_, head: string, p: string) => head + p.toUpperCase())
    .replace(/^([a-h])([a-h][1-8])/, '$1x$2')
  const candidates = [san]
  if (/^b[a-h1-8x]/.test(text)) candidates.push('B' + text.slice(1))
  if (!candidates.some((c) => SAN_MOVE.test(c))) return { error: 'unreadable' }
  for (const c of candidates) {
    if (!SAN_MOVE.test(c)) continue
    const move = sanMove(fen, BARE_PROMOTION.test(c) ? `${c}=Q` : c)
    if (move) return { move }
  }
  return { error: 'illegal' }
}

/** The initial position as a position key (see `fenKey`). */
export const START_FEN_KEY = 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq -'

/**
 * A position's key as the backend stores it (`util/fen.py::fen_key`): the
 * FEN without the move counters. chess.js, like python-chess, only writes
 * an en passant square when the capture is legal, so the keys agree.
 */
export function fenKey(fen: string): string {
  return fen.split(' ').slice(0, 4).join(' ')
}

/** A full FEN for a position key (counters added), for the board and chess.js. */
export function keyFen(key: string): string {
  return key.split(' ').length === 4 ? `${key} 0 1` : key
}

/** The UCI of a SAN move in a position; null when it is not legal there. */
export function sanToUci(fen: string, san: string): string | null {
  const move = sanMove(fen, san)
  return move ? move.from + move.to + (move.promotion ?? '') : null
}

function sanMove(fen: string, san: string): Move | null {
  try {
    return new Chess(fen).move(san)
  } catch {
    return null
  }
}
