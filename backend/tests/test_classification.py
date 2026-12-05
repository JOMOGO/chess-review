import chess
import chess.engine
import pytest

from chess_review.engine.analysis_orchestrator import (
    classify_move,
    classify_phase,
    eval_to_cp,
    score_to_cp,
)


# --- eval_to_cp ---------------------------------------------------------------

def test_eval_to_cp_prefers_centipawns() -> None:
    assert eval_to_cp(35, None) == 35
    assert eval_to_cp(-120, None) == -120
    assert eval_to_cp(0, None) == 0


def test_eval_to_cp_mate_scores() -> None:
    # Positive = white mates, closer mates are worth more.
    assert eval_to_cp(None, 1) == 9990
    assert eval_to_cp(None, 3) == 9970
    assert eval_to_cp(None, -1) == -9990
    assert eval_to_cp(None, -3) == -9970
    assert eval_to_cp(None, 1) > eval_to_cp(None, 3) > 0
    assert eval_to_cp(None, -1) < eval_to_cp(None, -3) < 0


# --- score_to_cp + eval_to_cp: a position where the game is already over -------

def _board_after(sans: list[str]) -> chess.Board:
    board = chess.Board()
    for san in sans:
        board.push_san(san)
    return board


def _engine_info_for_mated_position(board: chess.Board) -> chess.engine.InfoDict:
    """What python-chess hands back when Stockfish analyses a checkmated
    position: ``info depth 0 score mate 0`` relative to the side to move,
    parsed as ``PovScore(Mate(-0), board.turn)`` (verified against
    python-chess 1.11's UCI info parser)."""
    assert board.is_checkmate()
    return {"depth": 0, "score": chess.engine.PovScore(chess.engine.Mate(-0), board.turn)}


def test_mate_already_given_by_white_is_positive() -> None:
    # Scholar's mate: white has mated, black is to move.
    board = _board_after(["e4", "e5", "Bc4", "Nc6", "Qh5", "Nf6", "Qxf7#"])
    cp, mate = score_to_cp(_engine_info_for_mated_position(board))
    assert eval_to_cp(cp, mate) >= 9990


def test_mate_already_given_by_black_is_negative() -> None:
    # Fool's mate: black has mated, white is to move.
    board = _board_after(["f3", "e5", "g4", "Qh4#"])
    cp, mate = score_to_cp(_engine_info_for_mated_position(board))
    assert eval_to_cp(cp, mate) <= -9990


def test_score_to_cp_regular_scores() -> None:
    board = chess.Board()
    info: chess.engine.InfoDict = {"score": chess.engine.PovScore(chess.engine.Cp(40), chess.WHITE)}
    assert score_to_cp(info) == (40, None)
    # Black to move, black thinks it's +40 -> white POV -40.
    board.push_san("e4")
    info = {"score": chess.engine.PovScore(chess.engine.Cp(40), chess.BLACK)}
    assert score_to_cp(info) == (-40, None)
    info = {"score": chess.engine.PovScore(chess.engine.Mate(2), chess.BLACK)}
    assert score_to_cp(info) == (None, -2)
    assert score_to_cp({}) == (None, None)


# --- classify_move --------------------------------------------------------------

@pytest.mark.parametrize(
    ("before", "actual", "best", "white", "expected"),
    [
        (50, 45, 50, "w", ("best", 5)),
        (50, 20, 50, "w", ("good", 30)),
        (50, -10, 50, "w", ("inaccuracy", 60)),
        (50, -100, 50, "w", ("mistake", 150)),
        (50, -300, 50, "w", ("blunder", 350)),
        # Black mover: evals are white-POV, so a rising number is bad for black.
        (-50, 100, -50, "b", ("mistake", 150)),
        (-50, -45, -50, "b", ("best", 5)),
    ],
)
def test_classify_move_thresholds(
    before: int, actual: int, best: int, white: str, expected: tuple[str, int]
) -> None:
    assert classify_move(before, actual, best, white == "w") == expected


def test_classify_move_loss_never_negative() -> None:
    assert classify_move(0, 100, 0, True) == ("best", 0)


def test_classify_move_miss() -> None:
    # Winning (+3), engine keeps +3, played move drops to +0.5.
    assert classify_move(300, 50, 300, True) == ("miss", 250)


def test_classify_move_dampening_when_already_decided() -> None:
    # Still crushing after the slip -> not punished.
    assert classify_move(900, 750, 900, True) == ("good", 150)
    assert classify_move(900, 650, 900, True) == ("inaccuracy", 250)
    # Already lost: everything is "good".
    assert classify_move(-900, -1500, -900, True) == ("good", 600)


# --- classify_phase -------------------------------------------------------------

def test_classify_phase_opening_middlegame_endgame() -> None:
    assert classify_phase(chess.Board(), 1) == "opening"
    # Full material but past ply 20 -> middlegame.
    assert classify_phase(chess.Board(), 21) == "middlegame"
    # Few pieces left -> endgame regardless of ply.
    assert classify_phase(chess.Board("8/5k2/8/8/8/8/2K1R3/8 w - - 0 1"), 60) == "endgame"
    assert classify_phase(chess.Board("8/5k2/8/8/8/8/2K1R3/8 w - - 0 1"), 5) == "endgame"


def test_classify_phase_boundary_counts() -> None:
    # 8 non-king pieces -> endgame, 9 -> middlegame.
    eight = chess.Board("4k3/pppp4/8/8/8/8/PPPP4/4K3 w - - 0 1")
    nine = chess.Board("4k3/ppppp3/8/8/8/8/PPPP4/4K3 w - - 0 1")
    assert classify_phase(eight, 40) == "endgame"
    assert classify_phase(nine, 40) == "middlegame"
