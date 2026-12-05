import chess

from chess_review.util.fen import fen_key

START_KEY = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq -"


def test_fen_key_strips_halfmove_and_fullmove() -> None:
    assert fen_key(chess.Board()) == START_KEY
    assert len(fen_key(chess.Board()).split(" ")) == 4


def test_fen_key_same_position_with_different_counters_is_equal() -> None:
    board = chess.Board()
    for san in ("Nf3", "Nf6", "Ng1", "Ng8"):
        board.push_san(san)
    # Same placement / side / castling / ep as the start, but counters differ.
    assert board.fen() != chess.Board().fen()
    assert fen_key(board) == START_KEY


def test_fen_key_keeps_side_to_move_and_castling() -> None:
    board = chess.Board()
    board.push_san("e4")
    key = fen_key(board)
    assert key.split(" ")[1] == "b"
    assert key.split(" ")[2] == "KQkq"

    board = chess.Board()
    for san in ("e4", "e5", "Ke2"):
        board.push_san(san)
    assert fen_key(board).split(" ")[2] == "kq"


def test_fen_key_transpositions_collapse() -> None:
    a = chess.Board()
    for san in ("Nf3", "Nf6", "Nc3"):
        a.push_san(san)
    b = chess.Board()
    for san in ("Nc3", "Nf6", "Nf3"):
        b.push_san(san)
    assert fen_key(a) == fen_key(b)


def test_fen_key_round_trips_into_a_board() -> None:
    board = chess.Board()
    for san in ("e4", "c5", "Nf3", "d6"):
        board.push_san(san)
    restored = chess.Board(fen_key(board) + " 0 1")
    assert restored.board_fen() == board.board_fen()
    assert restored.turn == board.turn
