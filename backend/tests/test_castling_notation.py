"""Castling stored as king-takes-rook ("e1h1", the Lichess cloud's notation)
is the same move as the king's two-square move ("e1g1", how played moves are
stored): the classifier, the deep-pass selection and migration 18 read a
stored move on its position before comparing (``util/uci.py``)."""

import uuid

import chess
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review import migrations
from chess_review.analysis.deep_pass import select_deep_positions
from chess_review.analysis.game_classification import (
    EvalEntry,
    MoveView,
    PositionView,
    classify_game_moves,
)
from chess_review.db import async_session, engine as app_engine
from chess_review.models import (
    Game,
    GameMove,
    MoveTactic,
    PositionEval,
    PracticeAttempt,
    PracticeDailyItem,
    PracticeDailyNoSet,
)
from chess_review.util.uci import same_move, standard_line, standard_uci

from test_migrations import _analyze

# White castles on move 4; black can still castle short too.
CASTLE_SANS = ["e4", "e5", "Nf3", "Nc6", "Bc4", "Bc5", "O-O"]


def _keys(sans: list[str]) -> list[str]:
    board = chess.Board()
    out = [" ".join(board.fen().split()[:4])]
    for san in sans:
        board.push_san(san)
        out.append(" ".join(board.fen().split()[:4]))
    return out


BEFORE_CASTLE = _keys(CASTLE_SANS)[6]


# --- the helper ----------------------------------------------------------------------

def test_standard_uci_reads_both_castling_notations() -> None:
    assert standard_uci(BEFORE_CASTLE, "e1h1") == "e1g1"
    assert standard_uci(BEFORE_CASTLE, "e1g1") == "e1g1"
    assert standard_uci(BEFORE_CASTLE + " 0 4", "e1h1") == "e1g1"  # a full FEN too
    black = "r3k2r/pppqbppp/2np1n2/4p3/4P3/2NP1N2/PPPQBPPP/R3K2R b KQkq -"
    assert standard_uci(black, "e8a8") == "e8c8"
    assert standard_uci(black, "e8h8") == "e8g8"
    # Not legal there, empty, unreadable position: unchanged.
    assert standard_uci(BEFORE_CASTLE, "e1c1") == "e1c1"
    assert standard_uci(BEFORE_CASTLE, "") == ""
    assert standard_uci("p0", "e1h1") == "e1h1"


def test_same_move_and_standard_line() -> None:
    assert same_move(BEFORE_CASTLE, "e1h1", "e1g1")
    assert same_move(BEFORE_CASTLE, "e1g1", "e1g1")
    assert not same_move(BEFORE_CASTLE, "d2d3", "e1g1")
    assert not same_move(BEFORE_CASTLE, "", "e1g1")
    # Both sides castle in the line; it stops converting at an illegal move.
    both = "r3k2r/pppqbppp/2np1n2/4p3/4P3/2NP1N2/PPPQBPPP/R3K2R w KQkq -"
    assert standard_line(both, "e1h1 e8a8 a2a3") == "e1g1 e8c8 a2a3"
    assert standard_line(both, "e1h1 a1a8 e8h8") == "e1g1 a1a8 e8h8"
    assert standard_line(BEFORE_CASTLE, "") == ""


# --- the classifier and the deep-pass selection ----------------------------------------

def _castle_game(best_uci: str, cp_before: int, cp_after: int) -> tuple[list[MoveView], dict[str, EvalEntry]]:
    keys = _keys(CASTLE_SANS)
    board = chess.Board()
    ucis = []
    for san in CASTLE_SANS:
        move = board.parse_san(san)
        ucis.append(move.uci())
        board.push(move)
    ids = [uuid.uuid4() for _ in keys]
    moves = [
        MoveView(
            id=uuid.uuid4(), ply=i + 1, uci=ucis[i], is_user_move=(i % 2 == 0),
            position_before_id=ids[i], position_after_id=ids[i + 1],
            position_before=PositionView(keys[i]), position_after=PositionView(keys[i + 1]),
        )
        for i in range(len(CASTLE_SANS))
    ]
    evals: dict[str, EvalEntry] = {
        str(pid): {"eval_cp": 0, "eval_mate": None, "best_move_uci": "", "pv": ""} for pid in ids
    }
    evals[str(ids[6])] = {"eval_cp": cp_before, "eval_mate": None,
                          "best_move_uci": best_uci, "pv": f"{best_uci} e8h8"}
    evals[str(ids[7])] = {"eval_cp": cp_after, "eval_mate": None, "best_move_uci": "", "pv": ""}
    return moves, evals


def test_castling_like_the_engine_said_is_the_best_move_in_either_notation() -> None:
    for best in ("e1h1", "e1g1"):
        moves, evals = _castle_game(best, cp_before=60, cp_after=-60)
        classify_game_moves(moves, "white", evals)
        castle = moves[6]
        assert (castle.classification, castle.cp_loss) == ("best", 0), best
    # Another best move: graded against the eval before the move.
    moves, evals = _castle_game("d2d3", cp_before=60, cp_after=-60)
    classify_game_moves(moves, "white", evals)
    assert (moves[6].classification, moves[6].cp_loss) == ("mistake", 120)


def test_castling_best_move_is_no_missed_tactic_candidate() -> None:
    def candidates(best: str) -> list[str]:
        moves, evals = _castle_game(best, cp_before=60, cp_after=60)
        selection = select_deep_positions(
            moves, evals, trigger_win_pct=99.0, missed_tactic_max=10, max_positions=0,
            is_done=lambda pid: False, forced={},
        )
        return selection.positions

    assert candidates("e1h1") == []
    assert candidates("e1g1") == []
    assert len(candidates("d2d3")) == 2  # the position before and after the move


# --- migration 18 --------------------------------------------------------------------------

async def test_step18_reclassifies_castling_and_keeps_notes_practice_and_streak(
    session: AsyncSession,
) -> None:
    gid = await _analyze(session, CASTLE_SANS)
    keys = _keys(CASTLE_SANS)
    async with async_session() as s:
        game = await s.get(Game, gid)
        assert game is not None
        castle = (await s.execute(
            select(GameMove).where(GameMove.game_id == gid, GameMove.ply == 7)
        )).scalar_one()
        # Stored evals as the Lichess cloud gives them, and the grade the
        # old literal comparison gave the castling move.
        await s.execute(update(PositionEval).where(
            PositionEval.position_id == castle.position_before_id,
        ).values(eval_cp=60, eval_mate=None, best_move_uci="e1h1", pv="e1h1 e8h8"))
        await s.execute(update(PositionEval).where(
            PositionEval.position_id == castle.position_after_id,
        ).values(eval_cp=-60, eval_mate=None))
        castle.classification, castle.cp_loss = "mistake", 120
        game.notes, game.is_bookmarked = "keep me", True
        s.add(PracticeAttempt(player_id=game.player_id, game_id=gid, ply=7, fen_key=keys[6],
                              correct=False, tries=2, solved=True, hint_used=False))
        s.add(PracticeDailyItem(player_id=game.player_id, day="2026-12-01", position=0,
                                game_id=gid, ply=7, fen_key=keys[6], source="new",
                                item="{}", outcome="solved", tries=1))
        s.add(PracticeDailyNoSet(player_id=game.player_id, day="2026-12-02"))
        await s.commit()

    async with app_engine.begin() as conn:
        summary = await migrations._step18_reclassify_castling_best_moves(conn)
    assert summary.startswith("1 game(s) re-classified") and summary.endswith("0 reset")
    assert "0 move(s) changed" not in summary

    async with async_session() as s:
        castle = (await s.execute(
            select(GameMove).where(GameMove.game_id == gid, GameMove.ply == 7)
        )).scalar_one()
        game = await s.get(Game, gid)
        attempts = (await s.execute(select(PracticeAttempt))).scalars().all()
        daily = (await s.execute(select(PracticeDailyItem))).scalars().all()
        no_set = (await s.execute(select(PracticeDailyNoSet))).scalars().all()
        motifs = (await s.execute(
            select(MoveTactic).join(GameMove, GameMove.id == MoveTactic.game_move_id)
            .where(GameMove.id == castle.id)
        )).scalars().all()
    assert (castle.classification, castle.cp_loss) == ("best", 0)
    assert game is not None and game.analyzed_at is not None
    assert (game.notes, game.is_bookmarked) == ("keep me", True)
    assert [(a.ply, a.tries, a.solved) for a in attempts] == [(7, 2, True)]
    assert [(d.day, d.outcome) for d in daily] == [("2026-12-01", "solved")]
    assert [n.day for n in no_set] == ["2026-12-02"]
    assert motifs == []


async def test_step18_is_registered_and_a_noop_on_a_fresh_database(app_db: None) -> None:
    assert (18, "reclassify-castling-best-moves") in [m[:2] for m in migrations.MIGRATIONS]
    assert migrations.LATEST_VERSION >= 18
    async with app_engine.begin() as conn:
        assert await migrations._step18_reclassify_castling_best_moves(conn) == (
            "0 game(s) re-classified, 0 move(s) changed, 0 reset"
        )


# --- the punishment insight ------------------------------------------------------------------

def test_punishment_reads_a_castling_best_move_on_its_position(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from chess_review.analytics import punishment

    assert punishment._san(BEFORE_CASTLE, "e1h1") == "O-O"
    assert punishment._san(BEFORE_CASTLE, "e1g1") == "O-O"
    assert punishment._san(BEFORE_CASTLE, "e1c1") is None
    seen: list[tuple[str, str, str, int | None]] = []

    def fake_motifs_of(fen_key: str, best: str, pv: str, mate: int | None) -> tuple[str, ...]:
        seen.append((fen_key, best, pv, mate))
        return ()

    monkeypatch.setattr(punishment, "_motifs_of", fake_motifs_of)
    both = "r3k2r/pppqbppp/2np1n2/4p3/4P3/2NP1N2/PPPQBPPP/R3K2R w KQkq -"
    punishment._motifs(both, ("e1h1", "e1h1 e8a8", None))
    assert seen == [(both, "e1g1", "e1g1 e8c8", None)]
