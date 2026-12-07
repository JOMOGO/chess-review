"""Game endpoints."""

import uuid
from typing import Annotated, Literal

import chess
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer, selectinload

from chess_review.analytics.common import best_stored_evals, user_accuracy_sql, user_avg_cpl_sql
from chess_review.api.deps import parse_timestamp, require_player
from chess_review.db import get_session
from chess_review.ingestion.source import game_url
from chess_review.ingestion.termination import UNKNOWN as UNKNOWN_TERMINATION
from chess_review.models import EndgameReach, Game, GameMove, MoveTactic, Position
from chess_review.schemas import GameUpdate
from chess_review.util.fen import fen_key
from chess_review.util.uci import standard_uci

router = APIRouter(tags=["games"])

# ``ingestion.termination.TERMINATIONS``; any other value is a 422.
Termination = Literal[
    "checkmate", "resignation", "timeout", "abandoned", "stalemate", "agreement",
    "repetition", "insufficient_material", "fifty_move", "timeout_vs_insufficient",
    "unknown",
]

# Moves of the engine's main line returned per position (the stored line is
# at most 5 moves; see engine/analysis_orchestrator.py).
PV_MAX_PLIES = 6


def _parse_position(position: str | None) -> str | None:
    """A FEN (full, or the 4-field ``fen_key``) -> its ``fen_key``; 422 for
    something that isn't a position."""
    if position is None or not position.strip():
        return None
    parts = position.split()
    if len(parts) == 4:
        parts += ["0", "1"]
    try:
        board = chess.Board(" ".join(parts))
    except ValueError:
        raise HTTPException(
            status_code=422, detail="position: not a valid FEN.",
        ) from None
    return fen_key(board)


# 404 for an unknown player rather than an empty list.
@router.get("/players/{player_id}/games", dependencies=[Depends(require_player)])
async def list_games(
    player_id: uuid.UUID,
    # ge=1: SQLite treats a negative LIMIT as "no limit".
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    time_class: str | None = None,
    user_color: str | None = None,
    user_result: str | None = None,
    opening_name: str | None = None,
    opening_search: str | None = Query(
        None,
        description="Case-insensitive substring match against opening_name.",
    ),
    eco: str | None = None,
    # Ratings as stored (chess.com's and Lichess's scales differ; combine
    # with ``provider`` to stay on one); anything outside is a typo.
    opp_rating_min: int | None = Query(None, ge=0, le=4000),
    opp_rating_max: int | None = Query(None, ge=0, le=4000),
    user_rating_min: int | None = Query(None, ge=0, le=4000),
    user_rating_max: int | None = Query(None, ge=0, le=4000),
    endgame: str | None = Query(
        None,
        description="Won-endgame bucket (e.g. KRPvKR): games that reached it "
        "with a winning eval (EndgameReach).",
    ),
    motif: str | None = Query(
        None,
        description="Tactical motif (e.g. fork): games where one of your "
        "moves missed it (MoveTactic).",
    ),
    position: str | None = Query(
        None,
        description="FEN or fen_key: games that pass through this position "
        "(after any move).",
    ),
    termination: Termination | None = Query(
        None,
        description="How the game ended (checkmate, resignation, timeout, ...). "
        "'unknown' also matches games without a stored reason.",
    ),
    played_from: str | None = Query(
        None,
        description="ISO timestamp. Only include games with played_at >= this.",
    ),
    played_to: str | None = Query(
        None,
        description="ISO timestamp. Only include games with played_at <= this.",
    ),
    analyzed: bool | None = Query(
        None,
        description="If true, only return analyzed games. If false, only unanalyzed.",
    ),
    # Annotated, so a direct call without it gets a plain None.
    bookmarked: Annotated[bool | None, Query(
        description="If true, only bookmarked games; if false, only the others.",
    )] = None,
    provider: Annotated[Literal["chesscom", "lichess"] | None, Query(
        description="Only games from this source (one account of the player). "
        "Makes the rating filters meaningful: the two sites' ratings are "
        "different scales.",
    )] = None,
    sort: str = Query(
        "played_at",
        pattern="^(played_at|opp_rating|user_rating|ply_count)$",
    ),
    order: str = Query("desc", pattern="^(asc|desc)$"),
    session: AsyncSession = Depends(get_session),
) -> dict[str, object]:
    filters: list = [Game.player_id == player_id]

    if time_class:
        filters.append(Game.time_class == time_class)
    if user_color:
        filters.append(Game.user_color == user_color)
    if user_result:
        filters.append(Game.user_result == user_result)
    if opening_name:
        filters.append(Game.opening_name == opening_name)
    if opening_search:
        filters.append(Game.opening_name.ilike(f"%{opening_search}%"))
    if eco:
        filters.append(Game.eco == eco)
    # Group filters as ``Game.id IN (subquery)`` rather than joins, so a game
    # with several matching moves (or a repeated position) counts once.
    if endgame:
        filters.append(Game.id.in_(
            select(EndgameReach.game_id).where(EndgameReach.bucket == endgame)
        ))
    if motif:
        filters.append(Game.id.in_(
            select(GameMove.game_id)
            .join(MoveTactic, MoveTactic.game_move_id == GameMove.id)
            .where(MoveTactic.motif == motif, GameMove.is_user_move.is_(True))
        ))
    position_key = _parse_position(position)
    if position_key is not None:
        filters.append(Game.id.in_(
            select(GameMove.game_id)
            .join(Position, Position.id == GameMove.position_after_id)
            .where(Position.fen_key == position_key)
        ))
    if termination == UNKNOWN_TERMINATION:
        filters.append(or_(Game.termination.is_(None), Game.termination == UNKNOWN_TERMINATION))
    elif termination is not None:
        filters.append(Game.termination == termination)
    if analyzed is True:
        filters.append(Game.analyzed_at.isnot(None))
    elif analyzed is False:
        filters.append(Game.analyzed_at.is_(None))
    if bookmarked is not None:
        filters.append(Game.is_bookmarked == bookmarked)
    if provider is not None:
        filters.append(Game.provider == provider)

    if opp_rating_min is not None or opp_rating_max is not None:
        lo = opp_rating_min if opp_rating_min is not None else 0
        hi = opp_rating_max if opp_rating_max is not None else 9999
        filters.append(
            or_(
                and_(
                    Game.user_color == "white",
                    Game.black_rating.isnot(None),
                    Game.black_rating >= lo,
                    Game.black_rating < hi,
                ),
                and_(
                    Game.user_color == "black",
                    Game.white_rating.isnot(None),
                    Game.white_rating >= lo,
                    Game.white_rating < hi,
                ),
            )
        )
    if user_rating_min is not None or user_rating_max is not None:
        lo = user_rating_min if user_rating_min is not None else 0
        hi = user_rating_max if user_rating_max is not None else 9999
        filters.append(
            or_(
                and_(
                    Game.user_color == "white",
                    Game.white_rating.isnot(None),
                    Game.white_rating >= lo,
                    Game.white_rating < hi,
                ),
                and_(
                    Game.user_color == "black",
                    Game.black_rating.isnot(None),
                    Game.black_rating >= lo,
                    Game.black_rating < hi,
                ),
            )
        )

    pf = parse_timestamp(played_from, "played_from")
    pt = parse_timestamp(played_to, "played_to")
    if pf is not None:
        filters.append(Game.played_at >= pf)
    if pt is not None:
        filters.append(Game.played_at <= pt)

    # The PGN is only shown on the review page (``get_game``); a list never
    # needs it, and it is the widest column of the table.
    stmt = (
        select(
            Game,
            user_accuracy_sql().label("accuracy"),
            user_avg_cpl_sql().label("avg_cpl"),
        )
        .options(defer(Game.pgn))
        .where(and_(*filters))
    )
    count_stmt = select(func.count()).select_from(Game).where(and_(*filters))

    if sort == "opp_rating":
        # Opponent rating depends on user_color — pick whichever isn't yours.
        sort_col = func.coalesce(
            case(
                (Game.user_color == "white", Game.black_rating),
                else_=Game.white_rating,
            ),
            0,
        )
    elif sort == "user_rating":
        sort_col = func.coalesce(
            case(
                (Game.user_color == "white", Game.white_rating),
                else_=Game.black_rating,
            ),
            0,
        )
    elif sort == "ply_count":
        sort_col = Game.ply_count
    else:
        sort_col = Game.played_at

    sort_expr = sort_col.desc() if order == "desc" else sort_col.asc()
    # Tie-break by played_at desc so pagination is stable when the primary sort
    # column has duplicates.
    if sort != "played_at":
        stmt = stmt.order_by(sort_expr, Game.played_at.desc())
    else:
        stmt = stmt.order_by(sort_expr)

    total = (await session.execute(count_stmt)).scalar() or 0
    stmt = stmt.offset(offset).limit(limit)
    result = await session.execute(stmt)
    rows = result.all()

    return {
        "total": total,
        "offset": offset,
        "limit": limit,
        "games": [
            {
                "id": str(g.id),
                "white_username": g.white_username,
                "black_username": g.black_username,
                "white_rating": g.white_rating,
                "black_rating": g.black_rating,
                "user_color": g.user_color,
                "result": g.result,
                "user_result": g.user_result,
                "time_control": g.time_control,
                "time_class": g.time_class,
                "provider": g.provider,
                # The game's page at its source (chess.com or Lichess).
                "source_url": game_url(g.provider, g.provider_game_id, g.time_class, g.user_color),
                "termination": g.termination or UNKNOWN_TERMINATION,
                "eco": g.eco,
                "opening_name": g.opening_name,
                "played_at": g.played_at.isoformat(),
                "ply_count": g.ply_count,
                "analyzed_at": g.analyzed_at.isoformat() if g.analyzed_at else None,
                # The user's stored accuracy and average CPL (None until analysed).
                "accuracy": accuracy,
                "avg_cpl": avg_cpl,
                "is_bookmarked": bool(g.is_bookmarked),
                "has_notes": bool(g.notes),
            }
            for g, accuracy, avg_cpl in rows
        ],
    }


@router.get("/games/{game_id}")
async def get_game(
    game_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
) -> dict[str, object]:
    stmt = (
        select(Game)
        .where(Game.id == game_id)
        .options(
            selectinload(Game.moves).selectinload(GameMove.position_before),
            selectinload(Game.moves).selectinload(GameMove.position_after),
        )
    )
    result = await session.execute(stmt)
    game = result.scalar_one_or_none()
    if not game:
        raise HTTPException(status_code=404, detail="Game not found")

    # The engine's recommended move and main line for every position a move
    # was played from, so the frontend can draw the "best move" arrow and
    # show the line without re-running the engine. Both come from the same
    # eval row: the deepest one (the most recent on a tie), the same choice
    # the analysis makes when it reads its cache.
    stored = await best_stored_evals(session, {m.position_before_id for m in game.moves})

    moves_out = []
    for m in game.moves:
        row = stored.get(m.position_before_id)
        fen_before = m.position_before.fen_key if m.position_before else None
        best_uci = _standard_uci(fen_before, row.best_move_uci) if row else None
        line = (
            _line_san(fen_before, row.pv or row.best_move_uci)
            if row is not None and fen_before else []
        )
        moves_out.append({
            "ply": m.ply,
            "san": m.san,
            "uci": m.uci,
            "fen_before": fen_before,
            "fen_after": m.position_after.fen_key if m.position_after else None,
            "clock_remaining_ms": m.clock_remaining_ms,
            "eval_before_cp": m.eval_before_cp,
            "eval_after_cp": m.eval_after_cp,
            "cp_loss": m.cp_loss,
            "classification": m.classification,
            "phase": m.phase,
            "is_user_move": m.is_user_move,
            "best_move_uci": best_uci or None,
            # The engine's main line from the position before this move, in
            # SAN, at most PV_MAX_PLIES long (its first move is the best move).
            "best_line_san": line,
        })

    # Accuracy per colour, stored with the classification
    # (analytics/accuracy.py); None until the game is analysed.
    accuracy: dict[str, float | None] = {
        "white": game.white_accuracy, "black": game.black_accuracy,
    }

    return {
        "id": str(game.id),
        "player_id": str(game.player_id),
        "white_username": game.white_username,
        "black_username": game.black_username,
        "white_rating": game.white_rating,
        "black_rating": game.black_rating,
        "user_color": game.user_color,
        "result": game.result,
        "user_result": game.user_result,
        "time_control": game.time_control,
        "time_class": game.time_class,
        "provider": game.provider,
        "source_url": game_url(
            game.provider, game.provider_game_id, game.time_class, game.user_color,
        ),
        "termination": game.termination or UNKNOWN_TERMINATION,
        "eco": game.eco,
        "opening_name": game.opening_name,
        "played_at": game.played_at.isoformat(),
        "ply_count": game.ply_count,
        "analyzed_at": game.analyzed_at.isoformat() if game.analyzed_at else None,
        "accuracy": accuracy,
        "pgn": game.pgn,
        "notes": game.notes,
        "is_bookmarked": bool(game.is_bookmarked),
        "moves": moves_out,
    }


@router.patch("/games/{game_id}")
async def update_game(
    game_id: uuid.UUID,
    body: GameUpdate,
    session: AsyncSession = Depends(get_session),
) -> dict[str, object]:
    """Change the user's note and/or bookmark on a game (only the fields
    sent). A blank note is stored as no note; a note longer than
    ``GAME_NOTES_MAX_CHARS`` is a 422. Nothing else about the game changes,
    and the insights cache is not touched: no analysis reads these fields
    (the lists that show the star are not cached)."""
    game = await session.get(Game, game_id, options=[defer(Game.pgn)])
    if game is None:
        raise HTTPException(status_code=404, detail="Game not found")
    changes = body.model_dump(exclude_unset=True)
    if "notes" in changes:
        notes = changes["notes"]
        game.notes = notes if notes is not None and notes.strip() else None
    if changes.get("is_bookmarked") is not None:
        game.is_bookmarked = bool(changes["is_bookmarked"])
    await session.commit()
    return {
        "id": str(game.id),
        "notes": game.notes,
        "is_bookmarked": bool(game.is_bookmarked),
    }


def _line_san(fen: str, pv: str, max_plies: int = PV_MAX_PLIES) -> list[str]:
    """A space-separated UCI line from the position ``fen`` (a ``fen_key``)
    as SAN, stopping at the first move that isn't legal there (an eval row
    from another source, or a truncated line) and after ``max_plies``."""
    try:
        board = chess.Board(fen + " 0 1")
    except ValueError:
        return []
    out: list[str] = []
    for uci in pv.split()[:max_plies]:
        try:
            # parse_uci also reads castling as king-takes-rook ("e1h1"), the
            # notation of the Lichess cloud evals.
            move = board.parse_uci(uci)
        except ValueError:
            break
        if not move:  # a null move ("0000") is no move of the line
            break
        out.append(board.san(move))
        board.push(move)
    return out


def _standard_uci(fen: str | None, uci: str | None) -> str | None:
    """A stored move in standard UCI: castling stored as king-takes-rook
    ("e1h1", from the Lichess cloud) becomes "e1g1"; anything that is not
    legal in ``fen`` is returned as it is."""
    if not fen or not uci:
        return uci
    return standard_uci(fen, uci)
