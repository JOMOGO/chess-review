"""The shared won-position definition, seen from each of its three consumers:
the ``miss`` classification, the won-endgame detection and the missed-wins
recommendation. A one-ply advantage must not count anywhere."""

import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import chess
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review.analysis.endgames import classify_endgame_bucket, detect_won_endgame
from chess_review.analysis.game_classification import (
    EvalEntry,
    MoveView,
    PositionView,
    classify_game_moves,
)
from chess_review.analytics import recommendations as rec
from chess_review.models import Game, GameMove, Player, Position

from conftest import store_facts

_SANS = ["e4", "e5", "Nf3", "Nc6", "Bc4", "Bc5", "c3", "Nf6", "d3", "d6"]


def _game(after_evals: list[int]) -> tuple[list[MoveView], dict[str, EvalEntry]]:
    """MoveViews for ``_SANS`` with the given white-POV eval after each ply
    (the start position is 0.00). No engine best move is stored, so the
    best move's eval is the eval before the move."""
    board = chess.Board()
    pos_ids = [uuid.uuid4() for _ in range(len(after_evals) + 1)]
    fens = [" ".join(board.fen().split()[:4])]
    ucis = []
    for san in _SANS[:len(after_evals)]:
        move = board.parse_san(san)
        ucis.append(move.uci())
        board.push(move)
        fens.append(" ".join(board.fen().split()[:4]))
    moves = [
        MoveView(
            id=uuid.uuid4(), ply=i + 1, uci=ucis[i], is_user_move=(i % 2 == 0),
            position_before_id=pos_ids[i], position_after_id=pos_ids[i + 1],
            position_before=PositionView(fens[i]), position_after=PositionView(fens[i + 1]),
        )
        for i in range(len(after_evals))
    ]
    evals: dict[str, EvalEntry] = {
        str(pid): {"eval_cp": cp, "eval_mate": None, "best_move_uci": "", "pv": ""}
        for pid, cp in zip(pos_ids, [0] + after_evals)
    }
    return moves, evals


# --- miss -------------------------------------------------------------------------

def test_miss_after_a_held_won_position() -> None:
    # White holds +2.5 from ply 3 to ply 6, then plays 7. c3 dropping to +0.2.
    moves, evals = _game([30, 30, 250, 250, 250, 250, 20])
    classify_game_moves(moves, "white", evals)
    assert (moves[6].classification, moves[6].cp_loss) == ("miss", 230)


def test_one_ply_advantage_given_back_is_not_a_miss() -> None:
    # Black blunders at ply 6 (+2.5 for one ply), white doesn't take it.
    moves, evals = _game([30, 30, 30, 30, 30, 250, 20])
    classify_game_moves(moves, "white", evals)
    assert (moves[6].classification, moves[6].cp_loss) == ("mistake", 230)


def test_miss_is_judged_per_mover() -> None:
    # Black holds -2.5 for four plies, then 8...Nf6 drops to -0.2.
    moves, evals = _game([0, -30, -250, -250, -250, -250, -250, -20])
    classify_game_moves(moves, "white", evals)
    assert moves[7].classification == "miss"


# --- won endgame -------------------------------------------------------------------

_ROOK_ENDING = "4k3/pp3ppp/2r5/8/8/2R5/PP3PPP/4K3 w - -"


def _eg_moves(evals: list[tuple[str, int]]) -> list[SimpleNamespace]:
    return [
        SimpleNamespace(
            ply=40 + i, phase=phase, eval_after_cp=cp,
            position_after=SimpleNamespace(fen_key=_ROOK_ENDING),
        )
        for i, (phase, cp) in enumerate(evals)
    ]


def test_won_endgame_needs_the_shared_definition() -> None:
    # Three plies at +3 in the endgame are a blip; a fourth makes it won.
    three = _eg_moves([("endgame", 300)] * 3 + [("endgame", 50)])
    assert detect_won_endgame(three, "white") is None
    four = _eg_moves([("endgame", 50)] + [("endgame", 300)] * 4)
    assert detect_won_endgame(four, "white") == {
        "entry_ply": 41, "bucket": "KRPvKRP", "user_cp_at_entry": 300,
    }
    # Plies outside the endgame break the run.
    mixed = _eg_moves([("middlegame", 300)] * 2 + [("endgame", 300)] * 3)
    assert detect_won_endgame(mixed, "white") is None
    # Black's point of view.
    assert detect_won_endgame(_eg_moves([("endgame", -300)] * 4), "black") is not None


def test_endgame_bucket_counts_pieces_not_pawns() -> None:
    board = chess.Board("4k3/pp3ppp/2r5/8/8/2RN4/PP3PPP/4K3 w - - 0 1")
    assert classify_endgame_bucket(board, "white") == "KRNPvKRP"
    assert classify_endgame_bucket(board, "black") == "KRPvKRNP"
    assert classify_endgame_bucket(chess.Board("4k3/8/8/8/8/8/8/R3K3 w - - 0 1"), "white") == "KRvK"


# --- missed wins ------------------------------------------------------------------

async def _missed_wins_game(
    session: AsyncSession, player_id: uuid.UUID, pos_id: uuid.UUID,
    evals: list[int], user_result: str, played_at: datetime,
) -> None:
    game = Game(
        player_id=player_id, provider="chesscom", provider_game_id=str(uuid.uuid4()),
        pgn="", white_username="w", black_username="b", user_color="white",
        result="*", user_result=user_result, time_control="180", time_class="blitz",
        played_at=played_at, ply_count=len(evals), analyzed_at=datetime.now(timezone.utc),
    )
    session.add(game)
    await session.flush()
    for i, cp in enumerate(evals):
        session.add(GameMove(
            game_id=game.id, ply=i + 1, san="x", uci="a2a3",
            position_before_id=pos_id, position_after_id=pos_id,
            is_user_move=(i % 2 == 0), eval_after_cp=cp, cp_loss=0, classification="good",
        ))
    await store_facts(session, game)


async def test_missed_wins_ignore_one_ply_spikes_and_unknown_results(session: AsyncSession) -> None:
    player = Player(provider="chesscom", username="t", username_lower="t")
    pos = Position(fen_key="k", material=0)
    session.add_all([player, pos])
    await session.flush()
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    spike = [0, 900, 0, -50, -300, -600]
    held = [0, 300, 300, 300, 300, -600]
    for i in range(5):
        await _missed_wins_game(session, player.id, pos.id, spike, "loss", t0 + timedelta(hours=i))
    await session.commit()
    # Five games that only touched +9 for one ply: no won positions at all.
    assert await rec._detect_missed_wins(session, player.id, since=None) == []

    for i in range(5):
        await _missed_wins_game(session, player.id, pos.id, held, "loss", t0 + timedelta(days=1, hours=i))
    await _missed_wins_game(session, player.id, pos.id, held, "unknown", t0 + timedelta(days=2))
    await session.commit()
    out = await rec._detect_missed_wins(session, player.id, since=None)
    assert len(out) == 1
    ev = out[0]["evidence"]
    assert ev["winning_positions"] == 5      # the unknown-result game is left out
    assert (ev["converted"], ev["drawn"], ev["lost"]) == (0, 0, 5)
