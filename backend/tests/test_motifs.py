"""The tactical motif detector (``analysis/motifs.py``).

Each repaired detector has two positions: one the old detector got wrong
(the moving piece taken for the piece behind it, or an attack, pin or trap
the moving piece already had before it moved) and one that must still be
found. All positions are made up for the test.
"""

import chess
import pytest

from chess_review.analysis.motifs import detect_motifs

# (name, fen, best move, engine line, mate score from White's view, motif, expected)
CASES = [
    # Discovered attack. A rook sliding back along its own rank is the moving
    # piece, not an uncovered one: it attacked the knight on d2 already.
    ("discovered: retreat along the line", "6k1/8/8/8/8/8/3n1R2/K7 w - - 0 1",
     "f2h2", "f2h2", None, "discovered_attack", False),
    ("discovered: knight uncovers the rook", "4q1k1/8/8/8/4N3/8/8/K3R3 w - - 0 1",
     "e4c5", "e4c5", None, "discovered_attack", True),
    # Removal of the defender. The knight on f6 never guarded h8; the bishop
    # that took it just attacks the rook from its new square.
    ("removal: capture that attacks something new", "k6r/8/5n2/6B1/8/8/8/K7 w - - 0 1",
     "g5f6", "g5f6 h8h1", None, "removal_of_defender", False),
    # The knight on f6 guarded the rook on h5, which the queen attacks.
    ("removal: the guard of the rook is taken", "k7/8/5n2/6Br/8/8/8/K2Q4 w - - 0 1",
     "g5f6", "g5f6 a8b8 d1h5", None, "removal_of_defender", True),
    # Pin. The rook already pinned the knight to the king from a1.
    ("pin: slides along an existing pin", "k7/8/8/n7/8/8/8/R5K1 w - - 0 1",
     "a1a2", "a1a2", None, "pin", False),
    ("pin: new pin", "k7/8/8/n7/8/8/8/1R4K1 w - - 0 1",
     "b1a1", "b1a1", None, "pin", True),
    # Fork. From a1 the queen already attacked both rooks.
    ("fork: both targets attacked before", "r7/4k3/8/8/8/8/2K5/Q6r w - - 0 1",
     "a1h8", "a1h8", None, "fork", False),
    ("fork: knight forks king and rook", "r3k3/8/8/1N6/8/8/8/4K3 w - - 0 1",
     "b5c7", "b5c7", None, "fork", True),
    # Smothered mate. The knight move uncovers a mate by the rook; the
    # knight itself gives no check.
    ("smothered: mate by the uncovered rook", "3rkr2/3p1p2/8/4N3/8/8/8/K3R3 w - - 0 1",
     "e5c6", "e5c6", None, "smothered_mate", False),
    ("smothered: Philidor's mate", "6rk/6pp/8/6N1/8/8/8/K7 w - - 0 1",
     "g5f7", "g5f7", 1, "smothered_mate", True),
    # Back-rank mate. The mate score is Black's (mate in 2 against White).
    ("back rank: mate is for the opponent", "6k1/5ppp/8/8/8/8/8/K2R4 w - - 0 1",
     "d1d8", "d1d8", -2, "back_rank_mate", False),
    ("back rank: mate for the mover", "6k1/5ppp/8/8/8/8/8/K2R4 w - - 0 1",
     "d1d8", "d1d8", 1, "back_rank_mate", True),
    # Deflection. The queen recaptures on the guarded square; it is not
    # pulled away from it.
    ("deflection: plain recapture", "3r2k1/4qppp/8/B7/8/8/8/3R2K1 w - - 0 1",
     "d1d8", "d1d8 e7d8 a5d8", None, "deflection", False),
    ("deflection: check pulls the king off the queen", "4k3/3q4/8/1B6/8/8/8/6KR w - - 0 1",
     "h1h8", "h1h8 e8f7 b5d7", None, "deflection", True),
    # Trapped piece. Taking a cornered knight that was already attacked is a
    # capture; the trap is the move that attacks a piece without a way out.
    ("trapped: capture of an attacked piece", "n3k3/8/3P4/2P5/8/8/8/R3K3 w - - 0 1",
     "a1a8", "a1a8", None, "trapped_piece", False),
    ("trapped: pawn traps the bishop", "k7/p6p/4p1p1/5b2/8/3P1P2/2P1P1P1/5B1K w - - 0 1",
     "g2g4", "g2g4 a7a6 g4f5", None, "trapped_piece", True),
]


@pytest.mark.parametrize(
    ("fen", "best", "pv", "mate", "motif", "expected"),
    [c[1:] for c in CASES],
    ids=[c[0] for c in CASES],
)
def test_detector(fen: str, best: str, pv: str, mate: int | None, motif: str, expected: bool) -> None:
    assert chess.Board(fen).is_valid()
    assert (motif in detect_motifs(fen, best, pv, mate)) is expected


def test_uncovered_mate_is_still_a_discovered_attack() -> None:
    motifs = detect_motifs("3rkr2/3p1p2/8/4N3/8/8/8/K3R3 w - - 0 1", "e5c6", "e5c6", None)
    assert motifs == ["discovered_attack"]


def test_castling_is_not_a_discovered_attack() -> None:
    # Castling puts the rook on f1, facing the knight on c1. The old
    # detector took the castled rook for a piece the king had uncovered.
    fen = "4k3/8/8/8/8/8/8/2n1K2R w K - 0 1"
    assert "discovered_attack" not in detect_motifs(fen, "e1g1", "e1g1", None)


def test_illegal_best_move_gives_nothing() -> None:
    assert detect_motifs(chess.STARTING_FEN, "e2e5", "e2e5", None) == []
