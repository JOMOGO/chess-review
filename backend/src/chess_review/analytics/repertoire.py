"""The player's opening repertoire and where the games left it.

A repertoire entry (``RepertoireMove``) is the move the player intends to
play in one position (``fen_key``, the position before the move, with the
player to move) with one colour. Only the player's own moves are stored;
the opponent's replies are whatever the games bring.

**Lines.** The entries are put in move order from the start where they
connect (:func:`connect_lines`): from the initial position, follow the
intended move of every entry reached and try every legal reply of the
opponent; an entry whose position comes up is reached by that line. Breadth
first, so an entry gets the shortest line to it (an entry reachable by two
move orders shows under the first). Entries never reached that way are
listed by position.

**The report** (:func:`repertoire_report`) is over every imported game of
the colour with moves, analysed or not: the moves are stored at import, and
nothing here needs an eval. For each game, the player's moves at repertoire
positions are walked in order (each position once per game): the intended
move means the game *followed* the repertoire there; any other move means
the game *left* it there, counted once, at that first position, and the
rest of the game is not looked at. A game that never meets a repertoire
position, or follows every one it meets, did not leave it. Positions are
matched by ``fen_key``, so a game that reaches a position by another move
order counts there too. Only plies up to ``REPORT_MAX_PLY`` are read: an
entry has no fixed ply (a transposition can reach it later), so the cap is
a generous fixed bound for the opening rather than the depth of the deepest
entry.

Scores are the chess-standard score rate of the games' results (win 1, draw
0.5, loss 0; games without a result left out), as on the opening pages.
Descriptive only: nothing here says that leaving the repertoire is good or
bad.
"""

from __future__ import annotations

import uuid
from collections import deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

import chess
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review.analytics.common import time_class_filter
from chess_review.models import Game, GameMove, Position, RepertoireMove
from chess_review.util.fen import fen_key as board_fen_key
from chess_review.util.uci import same_move, standard_uci

Color = Literal["white", "black"]
COLORS: tuple[Color, ...] = ("white", "black")

# Plies read per game for the report (see the module docstring).
REPORT_MAX_PLY = 60
# Most recent games listed per move played instead of the intended one.
RECENT_GAMES = 5
# Positions listed under "where your games leave most".
TOP_LEAVES = 5

_CHUNK = 500  # keeps IN (...) lists well under SQLite's parameter limit


class RepertoireError(ValueError):
    """A position or move that can't be a repertoire entry; the message is
    for the user."""


def board_of(fen: str) -> chess.Board:
    """A board from a ``fen_key`` (no move counters) or a full FEN."""
    parts = fen.split()
    if len(parts) == 4:
        fen = fen + " 0 1"
    elif len(parts) != 6:
        raise RepertoireError("That is not a position (a FEN is expected).")
    try:
        return chess.Board(fen)
    except ValueError:
        raise RepertoireError("That is not a position (a FEN is expected).") from None


def normalise_entry(color: Color, fen: str, move_uci: str) -> tuple[str, str]:
    """The ``fen_key`` and standard UCI move to store for an entry, or a
    ``RepertoireError`` when the position can't be read or is not a legal
    chess position, ``color`` is not to move there, or the move is not
    legal there. Castling may be given as the king taking its own rook
    ("e1h1"); it is stored as the king's two-square move."""
    board = board_of(fen.strip())
    if not board.is_valid():
        raise RepertoireError("That is not a legal chess position.")
    if board.turn != (color == "white"):
        raise RepertoireError(f"It is not {color.capitalize()}'s move in that position.")
    try:
        move = board.parse_uci(move_uci.strip())
    except ValueError:
        raise RepertoireError("That move is not legal in this position.") from None
    if not move:  # a null move ("0000")
        raise RepertoireError("That move is not legal in this position.")
    return board_fen_key(board), move.uci()


async def list_entries(
    session: AsyncSession, player_id: uuid.UUID, color: Color,
) -> list[RepertoireMove]:
    return list((await session.execute(
        select(RepertoireMove)
        .where(RepertoireMove.player_id == player_id, RepertoireMove.color == color)
        .order_by(RepertoireMove.created_at, RepertoireMove.id)
    )).scalars().all())


@dataclass
class _Line:
    """How an entry connects to the start: the moves (SAN) played before
    its position, and the entry it comes from (None for the first)."""

    path: list[str]
    parent: str | None


def connect_lines(color: Color, moves: dict[str, str]) -> dict[str, _Line]:
    """The line from the initial position to every entry that connects to
    it (``moves``: ``fen_key`` -> intended UCI move). Entries that don't
    connect are not in the answer."""
    found: dict[str, _Line] = {}
    queue: deque[str] = deque()
    start = chess.Board()
    if color == "white":
        key = board_fen_key(start)
        if key in moves:
            found[key] = _Line([], None)
            queue.append(key)
    else:
        for reply in start.legal_moves:
            san = start.san(reply)
            start.push(reply)
            key = board_fen_key(start)
            start.pop()
            if key in moves and key not in found:
                found[key] = _Line([san], None)
                queue.append(key)
    while queue:
        key = queue.popleft()
        board = board_of(key)
        try:
            move = board.parse_uci(moves[key])
        except ValueError:
            continue
        san = board.san(move)
        board.push(move)
        for reply in list(board.legal_moves):
            reply_san = board.san(reply)
            board.push(reply)
            nxt = board_fen_key(board)
            board.pop()
            if nxt in moves and nxt not in found:
                found[nxt] = _Line([*found[key].path, san, reply_san], key)
                queue.append(nxt)
    return found


def describe_entry(entry: RepertoireMove, line: _Line | None) -> dict[str, Any]:
    """An entry as the API gives it: the move in UCI and SAN, a full FEN to
    draw the position, the position after the move (to find it in the
    opening tree) and its line from the start (``path``: the SAN moves
    before it, ``ply``: the ply of the intended move), or ``None`` for both
    when it doesn't connect to the start."""
    board = board_of(entry.fen_key)
    san = entry.move_uci
    after = None
    try:
        move = board.parse_uci(entry.move_uci)
        san = board.san(move)
        board.push(move)
        after = board_fen_key(board)
    except ValueError:
        pass
    return {
        "id": str(entry.id),
        "color": entry.color,
        "fen_key": entry.fen_key,
        "fen": entry.fen_key + " 0 1",
        "move_uci": entry.move_uci,
        "san": san,
        "after_fen_key": after,
        "path": line.path if line is not None else None,
        "parent": line.parent if line is not None else None,
        "ply": len(line.path) + 1 if line is not None else None,
        "created_at": entry.created_at.isoformat(),
        "updated_at": entry.updated_at.isoformat(),
    }


@dataclass
class _Tally:
    games: int = 0
    wins: int = 0
    draws: int = 0
    losses: int = 0

    def add(self, result: str | None) -> None:
        self.games += 1
        if result == "win":
            self.wins += 1
        elif result == "draw":
            self.draws += 1
        elif result == "loss":
            self.losses += 1

    def out(self) -> dict[str, Any]:
        decided = self.wins + self.draws + self.losses
        return {
            "games": self.games,
            "wins": self.wins,
            "draws": self.draws,
            "losses": self.losses,
            "score_rate": round((self.wins + 0.5 * self.draws) / decided, 3) if decided else None,
        }


@dataclass
class _Alternative:
    san: str
    tally: _Tally = field(default_factory=_Tally)
    # Oldest first while collecting; only the last RECENT_GAMES are kept.
    recent: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class _PositionStats:
    followed: _Tally = field(default_factory=_Tally)
    left: dict[str, _Alternative] = field(default_factory=dict)

    @property
    def left_games(self) -> int:
        return sum(a.tally.games for a in self.left.values())


def _chunks(items: Sequence[Any], size: int = _CHUNK) -> Iterable[Sequence[Any]]:
    for i in range(0, len(items), size):
        yield items[i:i + size]


async def repertoire_report(
    session: AsyncSession,
    player_id: uuid.UUID,
    color: Color,
    moves: dict[str, str],
    since: datetime | None = None,
    time_class: str | None = None,
) -> tuple[dict[str, Any], dict[str, _PositionStats]]:
    """The totals for the colour and the statistics per repertoire position
    (``moves``: ``fen_key`` -> intended UCI move). See the module
    docstring for the rules."""
    filters: list[Any] = [
        Game.player_id == player_id, Game.user_color == color, Game.ply_count > 0,
    ]
    if since is not None:
        filters.append(Game.played_at >= since)
    filters += time_class_filter(time_class)

    total_games = int((await session.execute(
        select(func.count()).select_from(Game).where(*filters)
    )).scalar_one())
    stats: dict[str, _PositionStats] = {key: _PositionStats() for key in moves}

    key_of: dict[uuid.UUID, str] = {}
    for chunk in _chunks(list(moves)):
        for pid, key in (await session.execute(
            select(Position.id, Position.fen_key).where(Position.fen_key.in_(chunk))
        )).all():
            key_of[pid] = key

    rows: list[Any] = []
    for chunk in _chunks(list(key_of)):
        rows += (await session.execute(
            select(
                GameMove.game_id, GameMove.ply, GameMove.uci, GameMove.san,
                GameMove.position_before_id, Game.played_at, Game.user_result,
                Game.white_username, Game.black_username, Game.provider,
            )
            .join(Game, Game.id == GameMove.game_id)
            .where(
                *filters,
                GameMove.is_user_move.is_(True),
                GameMove.ply <= REPORT_MAX_PLY,
                GameMove.position_before_id.in_(chunk),
            )
        )).all()
    # Oldest game first, each game's moves in order.
    rows.sort(key=lambda r: (r.played_at, r.game_id, r.ply))

    reached = followed = left = 0
    current: uuid.UUID | None = None
    seen: set[str] = set()
    done = False
    for row in rows:
        if row.game_id != current:
            current = row.game_id
            seen = set()
            done = False
            reached += 1
            # A game counts as followed until it leaves.
            followed += 1
        if done:
            continue
        key = key_of[row.position_before_id]
        if key in seen:
            continue
        seen.add(key)
        at = stats[key]
        if same_move(key, moves[key], row.uci):
            at.followed.add(row.user_result)
            continue
        done = True
        followed -= 1
        left += 1
        uci = standard_uci(key, row.uci)
        alt = at.left.get(uci)
        if alt is None:
            alt = at.left[uci] = _Alternative(san=row.san)
        alt.tally.add(row.user_result)
        alt.recent.append({
            "game_id": str(row.game_id),
            "played_at": row.played_at.isoformat(),
            "opponent": row.black_username if color == "white" else row.white_username,
            "provider": row.provider,
            "result": row.user_result,
            "ply": row.ply,
        })
        del alt.recent[:-RECENT_GAMES]

    top = sorted(
        ((key, s.left_games, s.followed.games + s.left_games) for key, s in stats.items()),
        key=lambda t: (-t[1], -t[2], t[0]),
    )
    totals = {
        "games": total_games,
        "reached": reached,
        "followed": followed,
        "left": left,
        "top_leaves": [
            {"fen_key": key, "left": n, "reached": r}
            for key, n, r in top[:TOP_LEAVES] if n > 0
        ],
    }
    return totals, stats


def position_out(stats: _PositionStats) -> dict[str, Any]:
    """One repertoire position's statistics as the API gives them."""
    alternatives = sorted(
        stats.left.items(), key=lambda kv: (-kv[1].tally.games, kv[1].san),
    )
    return {
        "reached": stats.followed.games + stats.left_games,
        "followed": stats.followed.out(),
        "left": stats.left_games,
        "alternatives": [
            {"uci": uci, "san": alt.san, **alt.tally.out(), "recent": alt.recent[::-1]}
            for uci, alt in alternatives
        ],
    }


async def repertoire_view(
    session: AsyncSession,
    player_id: uuid.UUID,
    color: Color,
    *,
    report: bool = True,
    since: datetime | None = None,
    time_class: str | None = None,
) -> dict[str, Any]:
    """The repertoire of one colour: the entries (lines first, in move
    order; then the ones that don't connect to the start) and, with
    ``report``, what the games did at each and the totals."""
    entries = await list_entries(session, player_id, color)
    moves = {e.fen_key: e.move_uci for e in entries}
    lines = connect_lines(color, moves)
    described = [describe_entry(e, lines.get(e.fen_key)) for e in entries]
    out: dict[str, Any] = {"color": color, "report_max_ply": REPORT_MAX_PLY}
    if report:
        totals, stats = await repertoire_report(
            session, player_id, color, moves, since=since, time_class=time_class,
        )
        for d in described:
            d["report"] = position_out(stats[d["fen_key"]])
        out["totals"] = totals
    else:
        out["totals"] = None
    # Connected entries by ply, then the rest in the order they were made.
    described.sort(key=lambda d: (d["ply"] is None, d["ply"] or 0))
    out["entries"] = described
    return out

