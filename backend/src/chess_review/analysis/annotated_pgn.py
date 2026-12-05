"""A game as an annotated PGN: the review's findings in a form that other
programs (Lichess studies, ChessBase, Scid) read.

What goes in, per move of both players:

* ``[%eval ...]``: the evaluation after the move, from White's point of
  view, as decimal pawns (``0.17``, ``-1.30``) or a mate distance in moves
  (``#3``, ``#-2``). Left out after a checkmate (nothing to evaluate) and
  for a tablebase win whose distance to mate is unknown (no number would be
  true).
* ``[%clk h:mm:ss]``: the clock after the move, when the game has one.
* For an error, a NAG and a short comment, and the stored best move with
  the engine's main line as a variation. The NAGs follow the usual
  convention: ``$6`` (?!) inaccuracy, ``$2`` (?) mistake, ``$4`` (??)
  blunder. A *miss* (a won position given away) also gets ``$4``: it costs
  the game's result the way a blunder does, and the rest of the app treats
  it as a blunder's severity too (``analytics/punishment.py``). The comment
  still says "Miss", so nothing is lost.
* The user's note on the game as the comment before the first move.

The PGN is built with ``chess.pgn`` so it is valid (moves are checked
against the board); the original headers are kept.
"""

from __future__ import annotations

import io
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

import chess
import chess.engine
import chess.pgn

from chess_review.engine.scores import FORCED_RESULT_CP, MATED_CP, TB_WIN_CP

ANNOTATOR = "Chess Review"

NAG_FOR_CLASS: dict[str, int] = {
    "inaccuracy": chess.pgn.NAG_DUBIOUS_MOVE,   # $6  ?!
    "mistake": chess.pgn.NAG_MISTAKE,           # $2  ?
    "blunder": chess.pgn.NAG_BLUNDER,           # $4  ??
    "miss": chess.pgn.NAG_BLUNDER,              # $4  ?? (see the module docstring)
}

_CLASS_WORD = {
    "inaccuracy": "Inaccuracy",
    "mistake": "Mistake",
    "blunder": "Blunder",
    "miss": "Miss (the won position is gone)",
}


@dataclass
class ExportMove:
    """What the export needs of one stored move."""

    ply: int
    uci: str
    classification: str | None
    eval_after_cp: int | None        # ``eval_to_cp`` scale, White's view
    clock_remaining_ms: int | None
    best_move_uci: str | None        # stored best move in the position before
    pv: str                          # stored main line from the position before (UCI)


@dataclass
class ExportGame:
    pgn: str                         # the original PGN (may be empty)
    white: str
    black: str
    white_rating: int | None
    black_rating: int | None
    result: str
    played_at: datetime
    time_control: str
    eco: str | None
    opening_name: str | None
    start_fen: str | None            # position before the first move (fen_key or FEN)
    notes: str | None
    moves: Sequence[ExportMove]


def pov_score(eval_cp: int | None) -> chess.engine.PovScore | None:
    """A stored ``eval_to_cp`` value as a White-POV score for ``[%eval]``,
    or ``None`` when nothing should be written (no eval, a checkmated
    position, a tablebase win without a distance to mate).

    The scale (``engine/scores.py``): centipawns; mate in ``n`` is
    ``±(10000 - 10 n)``; ``±MATED_CP`` is checkmate; ``±TB_WIN_CP`` a
    tablebase win of unknown length."""
    if eval_cp is None:
        return None
    size = abs(eval_cp)
    sign = 1 if eval_cp > 0 else -1
    if size >= MATED_CP or size == TB_WIN_CP:
        return None
    if size > FORCED_RESULT_CP:
        moves = round((MATED_CP - size) / 10)
        if moves < 1:
            return None
        return chess.engine.PovScore(chess.engine.Mate(sign * moves), chess.WHITE)
    return chess.engine.PovScore(chess.engine.Cp(eval_cp), chess.WHITE)


def _safe_comment(text: str) -> str:
    """A note as PGN comment text: ``}`` would end the comment and ``[%``
    would start a command that other programs interpret, so both are
    defused. Newlines are allowed in a comment."""
    return text.replace("}", ")").replace("[%", "[ %").strip()


def _original(pgn: str) -> chess.pgn.Game | None:
    if not pgn.strip():
        return None
    try:
        game = chess.pgn.read_game(io.StringIO(pgn))
    except (ValueError, IndexError):
        return None
    return game


def _headers(game: ExportGame, original: chess.pgn.Game | None) -> dict[str, str]:
    if original is not None:
        headers = dict(original.headers)
    else:
        headers = {
            "Event": "Casual game",
            "Site": "?",
            "Date": game.played_at.strftime("%Y.%m.%d"),
            "Round": "-",
            "White": game.white,
            "Black": game.black,
            "Result": game.result,
        }
        if game.white_rating is not None:
            headers["WhiteElo"] = str(game.white_rating)
        if game.black_rating is not None:
            headers["BlackElo"] = str(game.black_rating)
        if game.time_control:
            headers["TimeControl"] = game.time_control
        if game.eco:
            headers["ECO"] = game.eco
        if game.opening_name:
            headers["Opening"] = game.opening_name
    headers["Annotator"] = ANNOTATOR
    return headers


def _start_board(game: ExportGame, out: chess.pgn.Game) -> chess.Board:
    board = out.board()
    if game.start_fen:
        parts = game.start_fen.split()
        fen = " ".join(parts + ["0", "1"]) if len(parts) == 4 else game.start_fen
        try:
            wanted = chess.Board(fen)
        except ValueError:
            return board
        if wanted.board_fen() != board.board_fen() or wanted.turn != board.turn:
            out.setup(wanted)
            return out.board()
    return board


def _add_line(node: chess.pgn.GameNode, board: chess.Board, pv: str) -> None:
    """Add the UCI line ``pv`` from ``board`` as a variation of ``node``
    (its first move first), stopping at the first move that is not legal."""
    board = board.copy(stack=False)
    for token in pv.split():
        try:
            move = board.parse_uci(token)
        except ValueError:
            break
        node = node.add_variation(move)
        board.push(move)


def annotated_game(game: ExportGame) -> chess.pgn.Game:
    """The game with the review's annotations (see the module docstring)."""
    original = _original(game.pgn)
    out = chess.pgn.Game()
    out.headers.clear()
    for key, value in _headers(game, original).items():
        out.headers[key] = value
    board = _start_board(game, out)
    if game.notes and game.notes.strip():
        out.comment = _safe_comment(game.notes)

    node: chess.pgn.GameNode = out
    for m in game.moves:
        try:
            move = board.parse_uci(m.uci)
        except ValueError:
            break  # the stored moves no longer fit the board: stop here
        parent, before = node, board.copy(stack=False)
        node = parent.add_variation(move)
        board.push(move)

        score = None if board.is_checkmate() else pov_score(m.eval_after_cp)
        if score is not None:
            node.set_eval(score)
        if m.clock_remaining_ms is not None:
            node.set_clock(m.clock_remaining_ms / 1000)

        nag = NAG_FOR_CLASS.get(m.classification or "")
        if nag is None:
            continue
        node.nags.add(nag)
        text = f"{_CLASS_WORD[m.classification or '']}."
        best = _legal(before, m.best_move_uci)
        if best is not None and best != move:
            text += f" {before.san(best)} was best."
            line = m.pv if m.pv.split()[:1] == [best.uci()] else best.uci()
            _add_line(parent, before, line)
        node.comment = f"{node.comment} {text}".strip()
    out.headers["Result"] = game.result or out.headers.get("Result", "*")
    return out


def _legal(board: chess.Board, uci: str | None) -> chess.Move | None:
    if not uci:
        return None
    try:
        return board.parse_uci(uci)
    except ValueError:
        return None


def annotated_pgn(game: ExportGame) -> str:
    """The annotated game as PGN text."""
    exporter = chess.pgn.StringExporter(headers=True, variations=True, comments=True)
    return annotated_game(game).accept(exporter).strip() + "\n"


_UNSAFE = re.compile(r"[^A-Za-z0-9_-]+")


def safe_filename_part(text: str, fallback: str = "game") -> str:
    """Letters, digits, ``_`` and ``-`` only (usernames come from outside),
    at most 40 characters."""
    cleaned = _UNSAFE.sub("_", text).strip("_")[:40]
    return cleaned or fallback


def game_filename(game: ExportGame) -> str:
    """``<white>-vs-<black>-<yyyy-mm-dd>-annotated.pgn``."""
    return (
        f"{safe_filename_part(game.white, 'white')}-vs-{safe_filename_part(game.black, 'black')}"
        f"-{game.played_at.strftime('%Y-%m-%d')}-annotated.pgn"
    )
