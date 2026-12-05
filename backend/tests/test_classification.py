import chess
import chess.engine
import pytest

from chess_review.analysis.winning import WON_MIN_PLIES, held_won_position, won_run_starts
from chess_review.engine.analysis_orchestrator import (
    classify_move,
    classify_phase,
    eval_to_cp,
    score_to_cp,
)
from chess_review.engine.lichess_tablebase import dtm_plies_to_mate_moves, tablebase_score
from chess_review.engine.scores import MATED_CP, TB_WIN_CP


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


def test_classify_move_miss_needs_a_held_won_position() -> None:
    # Winning (+3), engine keeps +3, played move drops to +0.5.
    assert classify_move(300, 50, 300, True, won_before=True) == ("miss", 250)
    assert classify_move(-300, -50, -300, False, won_before=True) == ("miss", 250)
    # The same move without a won position held beforehand (e.g. the
    # opponent's blunder one ply ago) is graded by its loss.
    assert classify_move(300, 50, 300, True) == ("mistake", 250)
    assert classify_move(900, 50, 900, True) == ("blunder", 850)
    # Still clearly better afterwards: not a miss.
    assert classify_move(300, 120, 300, True, won_before=True) == ("mistake", 180)


def test_classify_move_dampening_when_already_decided() -> None:
    # Still crushing after the slip -> not punished.
    assert classify_move(900, 750, 900, True) == ("good", 150)
    assert classify_move(900, 650, 900, True) == ("inaccuracy", 250)
    assert classify_move(1500, 1000, 1500, True) == ("good", 500)
    # Already lost and only a little more lost: "good".
    assert classify_move(-900, -1500, -900, True) == ("good", 600)
    assert classify_move(900, 1500, 900, False) == ("good", 600)


def test_classify_move_best_also_in_decided_positions() -> None:
    assert classify_move(900, 895, 900, True) == ("best", 5)
    assert classify_move(-900, -905, -900, True) == ("best", 5)
    assert classify_move(900, 905, 900, False) == ("best", 5)
    # Mate in 3 -> mate in 2 (the engine's move).
    assert classify_move(9970, 9980, 9980, True) == ("best", 0)


def test_classify_move_won_position_given_up_is_not_damped() -> None:
    # +6 -> +2.5: no longer clearly winning -> ordinary grading.
    assert classify_move(600, 250, 600, True) == ("blunder", 350)
    assert classify_move(-600, -250, -600, False) == ("blunder", 350)


def test_classify_move_losing_a_forced_mate() -> None:
    # Mate in 3 -> +6: a mistake, not an inaccuracy.
    assert classify_move(9970, 600, 9970, True)[0] == "mistake"
    assert classify_move(-9970, -600, -9970, False)[0] == "mistake"
    # Mate -> +15: still totally winning, but the forced mate is gone.
    assert classify_move(9970, 1500, 9970, True)[0] == "inaccuracy"
    # Mate in 3 -> mate in 8: still a forced mate.
    assert classify_move(9970, 9920, 9970, True) == ("good", 50)


def test_classify_move_lost_position_sinking_deeper() -> None:
    # -3.5 -> -15 is a real deterioration, not "good".
    assert classify_move(-350, -1500, -350, True)[0] == "mistake"
    assert classify_move(350, 1500, 350, False)[0] == "mistake"
    # Allowing mate from -3.5.
    assert classify_move(-350, -9990, -350, True)[0] == "mistake"
    assert classify_move(350, 9990, 350, False)[0] == "mistake"
    # Allowing mate when already -10: at least an inaccuracy.
    assert classify_move(-1000, -9990, -1000, True)[0] == "inaccuracy"
    # Mate in 5 against you -> mate in 2 against you: you were mated anyway.
    assert classify_move(-9950, -9980, -9950, True) == ("good", 30)


def test_classify_move_damping_never_harsher_than_ordinary() -> None:
    # Crossing the forced-result line by a few centipawns.
    assert classify_move(8010, 7990, 8010, True) == ("good", 20)


def test_classify_move_tablebase_transitions() -> None:
    # 7 pieces (win without dtm) -> 6 pieces (dtm known): nobody loses
    # anything, for either colour and either side of the win.
    assert classify_move(TB_WIN_CP, 9500, TB_WIN_CP, True) == ("best", 0)
    assert classify_move(-TB_WIN_CP, -9500, -TB_WIN_CP, True) == ("best", 0)
    assert classify_move(-TB_WIN_CP, -9500, -TB_WIN_CP, False) == ("best", 0)
    assert classify_move(TB_WIN_CP, 9500, TB_WIN_CP, False) == ("best", 0)
    # Stockfish mate in 3 at 8 pieces -> tablebase win without dtm.
    assert classify_move(9970, TB_WIN_CP, 9970, True) == ("best", 0)
    assert classify_move(-9970, -TB_WIN_CP, -9970, False) == ("best", 0)
    # Stockfish -6 -> tablebase loss: a mistake (the forced loss is new to
    # the evaluation), not a blunder.
    assert classify_move(-600, -TB_WIN_CP, -600, True)[0] == "mistake"
    assert classify_move(600, TB_WIN_CP, 600, False)[0] == "mistake"


# --- classify_phase -------------------------------------------------------------

def test_classify_phase_opening_middlegame_endgame() -> None:
    assert classify_phase(chess.Board(), 1) == "opening"
    # Full material but past ply 20 -> middlegame.
    assert classify_phase(chess.Board(), 21) == "middlegame"
    # Few pieces left -> endgame regardless of ply.
    assert classify_phase(chess.Board("8/5k2/8/8/8/8/2K1R3/8 w - - 0 1"), 60) == "endgame"
    assert classify_phase(chess.Board("8/5k2/8/8/8/8/2K1R3/8 w - - 0 1"), 5) == "endgame"


def test_classify_phase_pawns_do_not_count() -> None:
    # Rook + five pawns each: a rook endgame.
    rook_ending = chess.Board("4k3/pp3ppp/2r5/8/8/2R5/PP3PPP/4K3 w - - 0 1")
    assert classify_phase(rook_ending, 40) == "endgame"
    # King and pawns only, any number of pawns.
    assert classify_phase(chess.Board("4k3/pppppppp/8/8/8/8/PPPPPPPP/4K3 w - - 0 1"), 40) == "endgame"


def test_classify_phase_piece_points_boundary() -> None:
    # Both sides together: 26 points (R+R+B each, Q+N each) -> endgame;
    # 28 (Q+R each) -> middlegame.
    assert classify_phase(chess.Board("1r1rb1k1/5ppp/8/8/8/8/5PPP/1R1RB1K1 w - - 0 1"), 40) == "endgame"
    assert classify_phase(chess.Board("3qn1k1/5ppp/8/8/8/8/5PPP/3QN1K1 w - - 0 1"), 40) == "endgame"
    assert classify_phase(chess.Board("3qr1k1/5ppp/8/8/8/8/5PPP/3QR1K1 w - - 0 1"), 40) == "middlegame"
    # Lopsided: two queens and a rook against a bare king (23) is an endgame,
    # queen + two rooks + bishop against a rook (27) is not.
    assert classify_phase(chess.Board("3qq1k1/5r2/8/8/8/8/8/6K1 w - - 0 1"), 40) == "endgame"
    assert classify_phase(chess.Board("1r4k1/5ppp/8/8/8/8/5PPP/1R1RBQK1 w - - 0 1"), 40) == "middlegame"


# --- won position (analysis/winning.py) -------------------------------------------

def test_won_position_needs_four_consecutive_plies() -> None:
    assert WON_MIN_PLIES == 4
    # One-ply spike: never a won position.
    spike = [(1, 0), (2, 900), (3, 0), (4, 0)]
    assert won_run_starts(spike) == [None, None, None, None]
    assert not held_won_position(spike)
    # Three plies at +2 are not enough, four are; the run starts at ply 3.
    evals = [(1, 50), (2, 150), (3, 250), (4, 300), (5, 220), (6, 200), (7, 90)]
    assert won_run_starts(evals) == [None, None, None, None, None, 3, None]
    assert held_won_position(evals)


def test_won_position_run_breaks_on_missing_eval_or_ply_gap() -> None:
    assert won_run_starts([(1, 300), (2, 300), (3, None), (4, 300), (5, 300)]) == [None] * 5
    assert won_run_starts([(1, 300), (2, 300), (4, 300), (5, 300)]) == [None] * 4


# --- tablebase scores ------------------------------------------------------------

def test_tablebase_dtm_is_converted_from_plies_to_moves() -> None:
    assert dtm_plies_to_mate_moves(1) == 1
    assert dtm_plies_to_mate_moves(7) == 4
    assert dtm_plies_to_mate_moves(-8) == -4
    assert dtm_plies_to_mate_moves(-2) == -1


def test_tablebase_score() -> None:
    white = chess.Board("8/8/8/8/8/2k5/8/K1Q5 w - - 0 1")
    black = chess.Board("8/8/8/8/8/2k5/8/K1Q5 b - - 0 1")
    # Win / loss with a dtm: mate in moves, white POV.
    assert tablebase_score(white, "win", 7) == (None, 4)
    assert tablebase_score(black, "loss", -8) == (None, 4)
    assert tablebase_score(black, "win", 9) == (None, -5)
    # Without a dtm (7 pieces): a fixed forced win, not mate in 1.
    assert tablebase_score(white, "win", None) == (TB_WIN_CP, None)
    assert tablebase_score(black, "maybe-loss", None) == (TB_WIN_CP, None)
    assert tablebase_score(black, "win", None) == (-TB_WIN_CP, None)
    # The 50-move rule turns these into draws.
    assert tablebase_score(white, "cursed-win", 31) == (0, None)
    assert tablebase_score(black, "blessed-loss", -40) == (0, None)
    assert tablebase_score(white, "draw", None) == (0, None)
    assert tablebase_score(white, "unknown", None) is None


def test_tablebase_score_checkmate_is_the_mated_sentinel() -> None:
    mated = chess.Board("k7/1Q6/1K6/8/8/8/8/8 b - - 0 1")
    assert mated.is_checkmate()
    assert tablebase_score(mated, "loss", 0, True) == (MATED_CP, None)
    score = tablebase_score(mated, "loss", 0)
    assert score is not None and eval_to_cp(*score) == MATED_CP
