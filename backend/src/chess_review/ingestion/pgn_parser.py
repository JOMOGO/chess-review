"""PGN parsing and game data extraction.

:func:`parse_game_pgn` is the part every source shares: it reads the PGN,
refuses what the analysis can't handle (:class:`GameSkipped`) and walks the
moves. :func:`parse_chesscom_game` (here) and
``ingestion.lichess.parse_lichess_game`` add what comes from the source's
own JSON and return the internal form the importer stores (see
:func:`build_parsed_game`).

Only standard chess from the normal starting position is imported. The
analysis, the classification and the stored positions (``fen_key``) assume
it: a Chess960 game loses its castling rules, a crazyhouse position has
pockets the engine can't be given, and a game from a set-up position would
be classified as if it started from the normal one.
"""

import io
import logging
import re
import unicodedata
from datetime import datetime, timezone
from typing import Any

import chess
import chess.pgn

from chess_review.ingestion.termination import game_termination
from chess_review.util.fen import fen_key
from chess_review.util.time_control import move_times

logger = logging.getLogger(__name__)

# Matches chess.com %clk annotation like {[%clk 0:04:52.3]}
CLK_PATTERN = re.compile(r"\[%clk (\d+):(\d+):(\d+(?:\.\d+)?)\]")

# Why a game was not imported (``GameSkipped.reason``). The importer counts
# them per reason and reports them on the job.
SKIP_VARIANT = "variant"          # not standard chess (Chess960, crazyhouse, ...)
SKIP_SETUP = "setup"              # started from a set-up position
SKIP_ABORTED = "aborted"          # aborted or never started (no real game)
SKIP_UNREADABLE = "unreadable"    # no PGN, or a PGN that can't be read in full
SKIP_NOT_PLAYER = "not_player"    # the player is on neither side
SKIP_REASONS: tuple[str, ...] = (
    SKIP_VARIANT, SKIP_SETUP, SKIP_ABORTED, SKIP_UNREADABLE, SKIP_NOT_PLAYER,
)


class GameSkipped(Exception):
    """The game is not imported; ``reason`` is one of :data:`SKIP_REASONS`,
    ``detail`` says more for the log (the variant name, the parse error)."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


_STANDARD_START_KEY = fen_key(chess.Board())

# ``[Variant]`` values that mean standard chess. Lichess writes
# ``[Variant "Standard"]`` on every standard game, so the header's presence
# says nothing; its value does.
_STANDARD_VARIANTS = frozenset({"", "standard", "chess"})
# Lichess's name for a standard game from a set-up position (with a FEN).
_FROM_POSITION_VARIANTS = frozenset({"from position", "fromposition"})

_HEADER = r'^\[{name} "([^"]*)"\]'


def _pgn_header(pgn: str, name: str) -> str | None:
    match = re.search(_HEADER.format(name=name), pgn, re.M)
    return match.group(1) if match else None


def is_standard_start(fen: str | None) -> bool:
    """``fen`` is the normal starting position (or there is none)."""
    if fen is None or not fen.strip():
        return True
    try:
        board = chess.Board(fen.strip())
    except ValueError:
        return False
    return fen_key(board) == _STANDARD_START_KEY


def check_standard_pgn(pgn: str) -> None:
    """Raise :class:`GameSkipped` unless the PGN headers describe standard
    chess from the normal starting position. Read with regular expressions
    before the PGN is parsed: python-chess raises on a variant it does not
    know (bughouse, odds chess) instead of reading the game."""
    variant = (_pgn_header(pgn, "Variant") or "").strip()
    if variant.lower() not in _STANDARD_VARIANTS | _FROM_POSITION_VARIANTS:
        raise GameSkipped(SKIP_VARIANT, variant)
    if not is_standard_start(_pgn_header(pgn, "FEN")):
        raise GameSkipped(SKIP_SETUP, "FEN header")
    if variant.lower() in _FROM_POSITION_VARIANTS and _pgn_header(pgn, "FEN") is None:
        raise GameSkipped(SKIP_SETUP, variant)


def parse_clock_comment(comment: str) -> int | None:
    """Extract clock remaining in milliseconds from a move comment."""
    m = CLK_PATTERN.search(comment)
    if not m:
        return None
    hours = int(m.group(1))
    minutes = int(m.group(2))
    seconds = float(m.group(3))
    return int((hours * 3600 + minutes * 60 + seconds) * 1000)


def chesscom_game_id(raw: dict[str, Any]) -> str:
    """``provider_game_id`` of a chess.com API game dict: the last segment of
    its URL, or its ``end_time`` when there is no URL.

    The importer also uses this to recognise games that are already stored
    without parsing their PGN, so this is the only place it may be derived.
    """
    url = raw.get("url", "")
    return url.split("/")[-1] if url else str(raw.get("end_time", ""))


def parse_game_pgn(
    pgn_text: str | None,
    target_username: str,
    *,
    time_control: str,
    user_color: str | None = None,
    clock_starts_after_first_move: bool = False,
) -> dict[str, Any]:
    """Read one game's PGN and walk its moves.

    Raises :class:`GameSkipped` for a game that is not standard chess from
    the normal starting position, a PGN that can't be read in full (an
    illegal move, an unknown variant), and a game without the player.
    ``user_color`` is the player's side when the source says so; otherwise
    it comes from the ``White``/``Black`` headers (case-insensitive).

    Returns the fields every source shares: ``headers``, ``white_username``,
    ``black_username``, ``user_color``, ``result``, ``user_result``,
    ``ply_count``, ``moves``, ``positions``, ``final_board``.
    """
    if not pgn_text or not pgn_text.strip():
        raise GameSkipped(SKIP_UNREADABLE, "no PGN")
    check_standard_pgn(pgn_text)
    try:
        game = chess.pgn.read_game(io.StringIO(pgn_text))
    except (ValueError, IndexError) as e:
        raise GameSkipped(SKIP_UNREADABLE, str(e)) from e
    if game is None:
        raise GameSkipped(SKIP_UNREADABLE, "empty PGN")
    if game.errors:
        # python-chess stops at an illegal move and records it instead of
        # raising; importing the moves before it would store half a game.
        raise GameSkipped(SKIP_UNREADABLE, str(game.errors[0]))
    board = game.board()
    if type(board) is not chess.Board or board.chess960:
        raise GameSkipped(SKIP_VARIANT, type(board).__name__)
    if fen_key(board) != _STANDARD_START_KEY:
        raise GameSkipped(SKIP_SETUP, "start position")

    headers = game.headers
    white = headers.get("White", "") or "?"
    black = headers.get("Black", "") or "?"

    if user_color is None:
        target_lower = target_username.lower()
        if white.lower() == target_lower:
            user_color = "white"
        elif black.lower() == target_lower:
            user_color = "black"
        else:
            raise GameSkipped(SKIP_NOT_PLAYER, f"{white} vs {black}")

    result = headers.get("Result", "*")
    if result == "1-0":
        user_result = "win" if user_color == "white" else "loss"
    elif result == "0-1":
        user_result = "win" if user_color == "black" else "loss"
    elif result == "1/2-1/2":
        user_result = "draw"
    else:
        user_result = "unknown"

    # Walk moves
    moves_data: list[dict[str, Any]] = []
    positions: list[dict[str, Any]] = []
    positions.append({
        "fen_key": fen_key(board),
        "material": _count_material(board),
    })

    ply = 0
    node: chess.pgn.GameNode = game
    try:
        while node.variations:
            next_node = node.variation(0)
            move = next_node.move
            assert move is not None
            ply += 1

            pos_before_fk = fen_key(board)
            san = board.san(move)
            uci = move.uci()

            is_white_move = board.turn == chess.WHITE
            is_user_move = (user_color == "white" and is_white_move) or (
                user_color == "black" and not is_white_move
            )

            board.push(move)
            pos_after_fk = fen_key(board)

            moves_data.append({
                "ply": ply,
                "san": san,
                "uci": uci,
                "position_before_fen_key": pos_before_fk,
                "position_after_fen_key": pos_after_fk,
                "clock_remaining_ms": parse_clock_comment(next_node.comment),
                "is_user_move": is_user_move,
            })
            positions.append({
                "fen_key": pos_after_fk,
                "material": _count_material(board),
            })
            node = next_node
    except (ValueError, AssertionError) as e:
        raise GameSkipped(SKIP_UNREADABLE, f"move {ply}: {e}") from e

    spent = move_times(
        [m["clock_remaining_ms"] for m in moves_data], time_control,
        clock_starts_after_first_move=clock_starts_after_first_move,
    )
    for move_data, ms in zip(moves_data, spent):
        move_data["time_spent_ms"] = ms

    return {
        "headers": headers,
        "white_username": white,
        "black_username": black,
        "user_color": user_color,
        "result": result,
        "user_result": user_result,
        "ply_count": ply,
        "moves": moves_data,
        "positions": positions,
        "final_board": board,
    }


def build_parsed_game(
    walked: dict[str, Any],
    *,
    provider_game_id: str,
    pgn: str,
    white_rating: int | None,
    black_rating: int | None,
    time_control: str,
    time_class: str,
    termination: str,
    eco: str | None,
    opening_name: str | None,
    played_at: datetime,
) -> dict[str, Any]:
    """The internal form ``taskqueue.tasks._store_game`` stores, from the
    result of :func:`parse_game_pgn` and the source's own fields."""
    return {
        "provider_game_id": provider_game_id,
        "pgn": pgn,
        "white_username": walked["white_username"],
        "black_username": walked["black_username"],
        "white_rating": white_rating,
        "black_rating": black_rating,
        "user_color": walked["user_color"],
        "result": walked["result"],
        "user_result": walked["user_result"],
        "time_control": time_control,
        "time_class": time_class,
        "termination": termination,
        "eco": eco,
        "opening_name": opening_name,
        "played_at": played_at,
        "ply_count": walked["ply_count"],
        "moves": walked["moves"],
        "positions": walked["positions"],
    }


def parse_chesscom_game(raw: dict[str, Any], target_username: str) -> dict[str, Any]:
    """Parse a chess.com API game dict into our internal format.

    Raises :class:`GameSkipped` when the game can't be imported: another
    variant (``rules`` other than ``chess``), a set-up starting position,
    no or an unreadable PGN, or a game without the player.
    """
    rules = raw.get("rules")
    if isinstance(rules, str) and rules and rules != "chess":
        raise GameSkipped(SKIP_VARIANT, rules)
    pgn_text = raw.get("pgn")
    if not isinstance(pgn_text, str):
        raise GameSkipped(SKIP_UNREADABLE, "no PGN")
    time_control = (_pgn_header(pgn_text, "TimeControl") or "?").strip() or "?"
    walked = parse_game_pgn(pgn_text, target_username, time_control=time_control)
    headers = walked["headers"]

    return build_parsed_game(
        walked,
        provider_game_id=chesscom_game_id(raw),
        pgn=pgn_text,
        white_rating=_safe_int(headers.get("WhiteElo")),
        black_rating=_safe_int(headers.get("BlackElo")),
        time_control=headers.get("TimeControl", "?"),
        time_class=raw.get("time_class", "unknown"),
        termination=game_termination(raw, headers.get("Termination")),
        eco=headers.get("ECO"),
        opening_name=_parse_opening_name(headers.get("ECOUrl", "")),
        played_at=_parse_datetime(raw.get("end_time"), headers),
    )


def chesscom_game_time(raw: dict[str, Any]) -> datetime | None:
    """When a chess.com game ended (``end_time``), or None."""
    end_time = raw.get("end_time")
    if isinstance(end_time, (int, float)) and not isinstance(end_time, bool) and end_time > 0:
        return datetime.fromtimestamp(end_time, tz=timezone.utc)
    return None


# chess.com writes ECOUrls ending in "/Undefined" when their opening
# classifier doesn't match the position. Strip those so they're treated
# the same as an entirely missing opening.
_PLACEHOLDER_OPENING_NAMES = {"undefined", "unknown", ""}


def _parse_opening_name(eco_url: str) -> str | None:
    if not eco_url:
        return None
    slug = eco_url.rstrip("/").split("/")[-1]
    name = slug.replace("-", " ").strip()
    if not name or name.lower() in _PLACEHOLDER_OPENING_NAMES:
        return None
    return name


# Characters a chess.com opening name (read from its ECOUrl slug above) is
# assumed not to have: the slug is taken to drop apostrophes and accents and
# to turn ":" "," into dashes, and the dashes become spaces above. (Not
# checked against a fixture from chess.com; a stored chess.com name with
# one of these characters would mean the rule below needs changing.)
_APOSTROPHES = str.maketrans("", "", "'’‘`")
_SEPARATORS = re.compile(r"[:,\-‐-―]+")
_SPACES = re.compile(r"\s+")


def chesscom_style_opening_name(name: str | None) -> str | None:
    """An opening name in the form the chess.com parser stores, so the same
    opening from both sources groups together: accents removed ("Réti" ->
    "Reti"), apostrophes dropped ("King's" -> "Kings"), ":" "," and "-"
    turned into spaces ("Caro-Kann Defense: Advance Variation" -> "Caro
    Kann Defense Advance Variation"), spaces collapsed. Idempotent; a
    chess.com name comes back unchanged. Lichess names go through it at
    import and in migration 21. Where the two sites simply name a line
    differently (other words, or a variation chess.com names by its moves)
    the names stay different."""
    if name is None:
        return None
    decomposed = unicodedata.normalize("NFKD", name)
    text = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    text = text.translate(_APOSTROPHES)
    text = _SEPARATORS.sub(" ", text)
    text = _SPACES.sub(" ", text).strip()
    if not text or text.lower() in _PLACEHOLDER_OPENING_NAMES:
        return None
    return text


def _count_material(board: chess.Board) -> int:
    return sum(
        1 for sq in chess.SQUARES
        if (p := board.piece_at(sq)) and p.piece_type != chess.KING
    )


def _safe_int(val: Any) -> int | None:
    if val is None:
        return None
    try:
        return int(val)
    except (ValueError, TypeError):
        return None


def parse_pgn_datetime(headers: Any) -> datetime | None:
    """``UTCDate`` + ``UTCTime`` headers as an aware UTC datetime, or None."""
    date_str = headers.get("UTCDate", "")
    time_str = headers.get("UTCTime", "")
    if date_str and time_str:
        try:
            return datetime.strptime(
                f"{date_str} {time_str}", "%Y.%m.%d %H:%M:%S"
            ).replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return None


def _parse_datetime(end_time: Any, headers: Any) -> datetime:
    if end_time and isinstance(end_time, (int, float)):
        return datetime.fromtimestamp(end_time, tz=timezone.utc)
    return parse_pgn_datetime(headers) or datetime.now(timezone.utc)
