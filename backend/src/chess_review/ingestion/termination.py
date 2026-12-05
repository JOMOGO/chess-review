"""How a game ended, normalised to a small fixed list.

chess.com gives the reason twice:

* in the API's game JSON, per colour, as ``white.result`` / ``black.result``:
  ``win`` for the winner and the reason for the other side (``checkmated``,
  ``resigned``, ``timeout``, ``abandoned``, ...); in a draw both sides carry
  the draw reason (``agreed``, ``repetition``, ``stalemate``,
  ``insufficient``, ``50move``, ``timevsinsufficient``);
* in the PGN's ``Termination`` header, as free text: "X won by checkmate",
  "X won by resignation", "X won on time", "X won - game abandoned",
  "Game drawn by stalemate", "Game drawn by agreement", "Game drawn by
  repetition", "Game drawn by insufficient material", "Game drawn by timeout
  vs insufficient material", "Game drawn by 50-move rule".

The importer prefers the JSON (:func:`termination_from_chesscom`) and falls
back to the header (:func:`termination_from_header`); migration 10 fills
games imported before this existed from the header in their stored PGN.
Lichess games take their reason from the export's ``status``
(:func:`termination_from_lichess`); Lichess's own ``Termination`` header
("Normal", "Time forfeit") is too coarse to use.
Anything not recognised is :data:`UNKNOWN`, never a guess.
"""

from __future__ import annotations

import re
from typing import Any

import chess

CHECKMATE = "checkmate"
RESIGNATION = "resignation"
TIMEOUT = "timeout"
ABANDONED = "abandoned"
STALEMATE = "stalemate"
AGREEMENT = "agreement"
REPETITION = "repetition"
INSUFFICIENT_MATERIAL = "insufficient_material"
FIFTY_MOVE = "fifty_move"
TIMEOUT_VS_INSUFFICIENT = "timeout_vs_insufficient"
UNKNOWN = "unknown"

# Every stored value, in display order (decisive reasons first).
TERMINATIONS: tuple[str, ...] = (
    CHECKMATE, RESIGNATION, TIMEOUT, ABANDONED,
    STALEMATE, AGREEMENT, REPETITION, INSUFFICIENT_MATERIAL, FIFTY_MOVE,
    TIMEOUT_VS_INSUFFICIENT, UNKNOWN,
)

# Draws a player chose or allowed while (perhaps) better: the "draw from a
# won position" insight looks at these. Insufficient material, the 50-move
# rule and a flag against a lone king are not choices.
CHOSEN_DRAWS: tuple[str, ...] = (AGREEMENT, REPETITION, STALEMATE)

# chess.com ``result`` codes of the losing side or of both sides in a draw.
_CHESSCOM_CODES = {
    "checkmated": CHECKMATE,
    "resigned": RESIGNATION,
    "timeout": TIMEOUT,
    "abandoned": ABANDONED,
    "stalemate": STALEMATE,
    "agreed": AGREEMENT,
    "repetition": REPETITION,
    "insufficient": INSUFFICIENT_MATERIAL,
    "50move": FIFTY_MOVE,
    "timevsinsufficient": TIMEOUT_VS_INSUFFICIENT,
}

# ``Termination`` header texts. The winner's name comes first in a decisive
# result and is not part of the match (usernames are letters, digits, "_"
# and "-", so the pattern is anchored at the end).
_HEADER_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"won by checkmate$", re.I), CHECKMATE),
    (re.compile(r"won by resignation$", re.I), RESIGNATION),
    (re.compile(r"won on time$", re.I), TIMEOUT),
    (re.compile(r"won\s*-\s*game abandoned$", re.I), ABANDONED),
    (re.compile(r"won by abandonment$", re.I), ABANDONED),
    (re.compile(r"drawn by stalemate$", re.I), STALEMATE),
    (re.compile(r"drawn by (mutual )?agreement$", re.I), AGREEMENT),
    (re.compile(r"drawn by (threefold )?repetition$", re.I), REPETITION),
    (re.compile(r"drawn by timeout vs\.? insufficient material$", re.I), TIMEOUT_VS_INSUFFICIENT),
    (re.compile(r"drawn by insufficient material$", re.I), INSUFFICIENT_MATERIAL),
    (re.compile(r"drawn by 50[- ]move rule$", re.I), FIFTY_MOVE),
)

_TERMINATION_HEADER = re.compile(r'^\[Termination "([^"]*)"\]', re.M)


def termination_from_chesscom(white_result: str | None, black_result: str | None) -> str:
    """Normalised reason from the per-colour ``result`` codes of the API.

    The winner's side says ``win``; the reason is the other side's code. In
    a draw both sides carry the same code. An unknown code (variants such
    as ``kingofthehill``, or anything chess.com adds later) is
    :data:`UNKNOWN`.
    """
    codes = [c.strip().lower() for c in (white_result, black_result) if isinstance(c, str) and c]
    reasons = {_CHESSCOM_CODES[c] for c in codes if c in _CHESSCOM_CODES}
    if len(reasons) == 1:
        return reasons.pop()
    return UNKNOWN


def termination_from_header(text: str | None) -> str:
    """Normalised reason from the PGN ``Termination`` header text."""
    if not text:
        return UNKNOWN
    cleaned = " ".join(text.split())
    for pattern, reason in _HEADER_PATTERNS:
        if pattern.search(cleaned):
            return reason
    return UNKNOWN


def termination_from_pgn(pgn: str | None) -> str:
    """Normalised reason from the ``Termination`` header of a stored PGN
    (read with a regular expression: no need to parse the moves)."""
    if not pgn:
        return UNKNOWN
    match = _TERMINATION_HEADER.search(pgn)
    return termination_from_header(match.group(1) if match else None)


def termination_from_lichess(
    status: str | None, winner: str | None, final_board: chess.Board | None = None,
) -> str:
    """Normalised reason for a Lichess game from its ``status`` (and
    ``winner``) in the export JSON.

    * ``mate`` checkmate, ``resign`` resignation, ``stalemate`` stalemate;
    * ``outoftime``: the flag fell; without a winner the other side could
      not mate (Lichess then draws), which is ``timeout_vs_insufficient``;
    * ``timeout``: the opponent left the game and the remaining side claimed
      the win, which is ``abandoned`` here;
    * ``insufficientMaterialClaim``: a draw claimed for insufficient
      material;
    * ``draw`` covers a draw by agreement, by repetition, by the 50-move
      rule and by insufficient material alike; the final position tells
      them apart (``final_board``): insufficient material, a threefold
      repetition, the 50-move rule, and otherwise an agreement;
    * anything else (``cheat``, ``unknownFinish``, ``variantEnd``, or a
      status Lichess adds later) is :data:`UNKNOWN`. Aborted and unstarted
      games are not imported at all.
    """
    code = (status or "").strip()
    if code == "mate":
        return CHECKMATE
    if code == "resign":
        return RESIGNATION
    if code == "stalemate":
        return STALEMATE
    if code == "outoftime":
        return TIMEOUT if winner in ("white", "black") else TIMEOUT_VS_INSUFFICIENT
    if code == "timeout":
        return ABANDONED if winner in ("white", "black") else UNKNOWN
    if code == "insufficientMaterialClaim":
        return INSUFFICIENT_MATERIAL
    if code == "draw":
        if final_board is None:
            return UNKNOWN
        if final_board.is_insufficient_material():
            return INSUFFICIENT_MATERIAL
        if final_board.is_repetition(3):
            return REPETITION
        if final_board.halfmove_clock >= 100:
            return FIFTY_MOVE
        return AGREEMENT
    return UNKNOWN


def game_termination(raw: dict[str, Any], header_text: str | None) -> str:
    """The reason for an imported chess.com game: from the API's result
    codes when they are recognised, else from the ``Termination`` header."""
    white = raw.get("white")
    black = raw.get("black")
    from_json = termination_from_chesscom(
        white.get("result") if isinstance(white, dict) else None,
        black.get("result") if isinstance(black, dict) else None,
    )
    if from_json != UNKNOWN:
        return from_json
    return termination_from_header(header_text)
