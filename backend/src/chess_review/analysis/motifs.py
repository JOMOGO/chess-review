"""Tactical motif detection on the engine's preferred line.

Given a position the user reached and an engine PV they didn't follow, this
module classifies the kind of tactic the user missed: fork, pin, skewer,
discovered attack, removal of defender, back-rank mate.

All detectors are pure ``python-chess`` board predicates — no engine calls,
no ML. The intent is precision over recall: a false positive ("you missed
back-rank mates") is worse than a quiet miss, because it teaches the wrong
lesson.

Two rules every detector keeps (both were broken before round 5, and the
stored motifs were re-detected by migration 12):

* **The moving piece is not the piece behind it.** A piece that slides
  along a line and lands on it is still the piece that moved; it does not
  "uncover" anything, and the piece behind it stays blocked.
* **A motif is created by the move.** An attack, pin or skewer that the
  moving piece already had from its old square was on the board before the
  move and does not count.
"""

from __future__ import annotations

import chess

# Standard piece values (centipawn-ish, only used for ordering "more valuable").
_PIECE_VALUE = {
    chess.PAWN: 100,
    chess.KNIGHT: 320,
    chess.BISHOP: 330,
    chess.ROOK: 500,
    chess.QUEEN: 900,
    chess.KING: 100000,
}


# Public motif names. Kept as plain strings so they're easy to surface in the
# API without an enum dance.
FORK = "fork"
PIN = "pin"
SKEWER = "skewer"
DISCOVERED_ATTACK = "discovered_attack"
REMOVAL_OF_DEFENDER = "removal_of_defender"
BACK_RANK_MATE = "back_rank_mate"
SMOTHERED_MATE = "smothered_mate"
TRAPPED_PIECE = "trapped_piece"
DEFLECTION = "deflection"
PAWN_PROMOTION = "pawn_promotion"

ALL_MOTIFS = (
    FORK,
    PIN,
    SKEWER,
    DISCOVERED_ATTACK,
    REMOVAL_OF_DEFENDER,
    BACK_RANK_MATE,
    SMOTHERED_MATE,
    TRAPPED_PIECE,
    DEFLECTION,
    PAWN_PROMOTION,
)

# How the app names each motif: (label, singular, in a sentence), the same
# words as ``frontend/src/lib/motifs.ts`` (``motifLabel``, ``motifSingular``,
# ``motifInSentence``), so a recommendation's title and the page around it
# use one name. ``tests/test_motif_names.py`` keeps the two equal.
MOTIF_NAMES: dict[str, tuple[str, str, str]] = {
    FORK: ("Forks", "Fork", "forks"),
    PIN: ("Pins", "Pin", "pins"),
    SKEWER: ("Skewers", "Skewer", "skewers"),
    DISCOVERED_ATTACK: ("Discovered Attacks", "Discovered attack", "discovered attacks"),
    REMOVAL_OF_DEFENDER: ("Removal of Defender", "Removal of defender", "defender removals"),
    BACK_RANK_MATE: ("Back-Rank Mates", "Back-rank mate", "back-rank mates"),
    SMOTHERED_MATE: ("Smothered Mates", "Smothered mate", "smothered mates"),
    TRAPPED_PIECE: ("Trapped Pieces", "Trapped piece", "trapped pieces"),
    DEFLECTION: ("Deflections", "Deflection", "deflections"),
    PAWN_PROMOTION: ("Pawn Promotions", "Pawn promotion", "pawn promotions"),
}


def motif_in_sentence(motif: str) -> str:
    """The motif as a plural in the middle of a sentence ("forks"); an
    unknown one made readable ("double_check" -> "double check")."""
    names = MOTIF_NAMES.get(motif)
    return names[2] if names else motif.replace("_", " ")


_DIAGONALS = ((1, 1), (1, -1), (-1, 1), (-1, -1))
_ORTHOGONALS = ((1, 0), (-1, 0), (0, 1), (0, -1))


def detect_motifs(
    fen_before: str,
    best_uci: str,
    pv_uci: str,
    eval_mate: int | None,
) -> list[str]:
    """Return the motifs present on the engine's best move.

    ``fen_before`` is the position before the missed move. ``best_uci`` is
    the engine's first move on the PV. ``pv_uci`` is space-separated UCI
    moves of the PV (typically 5 moves). ``eval_mate`` is the engine's mate
    score from White's perspective if any, used only for back-rank-mate
    detection.

    Returns a deduplicated list of motif strings. Empty if nothing matched.
    """
    try:
        board = chess.Board(fen_before)
    except ValueError:
        return []

    try:
        best_move = chess.Move.from_uci(best_uci)
    except (ValueError, chess.InvalidMoveError):
        return []
    if best_move not in board.legal_moves:
        return []

    pv_moves: list[chess.Move] = []
    for tok in pv_uci.split():
        try:
            pv_moves.append(chess.Move.from_uci(tok))
        except (ValueError, chess.InvalidMoveError):
            break

    motifs: set[str] = set()

    if _is_back_rank_mate(board, best_move, eval_mate):
        motifs.add(BACK_RANK_MATE)

    if _is_deflection(board, best_move, pv_moves):
        motifs.add(DEFLECTION)

    if best_move.promotion is not None:
        motifs.add(PAWN_PROMOTION)

    mover_color = board.turn
    to_sq = best_move.to_square
    castling = board.is_castling(best_move)
    captured_piece = board.piece_at(to_sq)

    # Keep the position before the move: every "created by the move" check
    # compares against it.
    board_before = board.copy(stack=False)
    board.push(best_move)

    if _is_smothered_mate(board, best_move):
        motifs.add(SMOTHERED_MATE)

    if _is_trapped_piece(board_before, board, best_move, mover_color, pv_moves):
        motifs.add(TRAPPED_PIECE)

    if _is_fork(board_before, board, best_move, mover_color):
        motifs.add(FORK)

    pin_motif = _pin_or_skewer(board_before, board, best_move, mover_color)
    if pin_motif:
        motifs.add(pin_motif)

    if not castling and _is_discovered_attack(board, best_move, mover_color):
        motifs.add(DISCOVERED_ATTACK)

    # Removal-of-defender: the best move captured a defender, leaving the
    # piece it protected attacked and unprotected.
    if captured_piece is not None:
        if _is_removal_of_defender(
            board_before, board, to_sq, captured_piece, mover_color, pv_moves,
        ):
            motifs.add(REMOVAL_OF_DEFENDER)

    return sorted(motifs)


def _is_fork(
    board_before: chess.Board,
    board_after: chess.Board,
    move: chess.Move,
    mover_color: chess.Color,
) -> bool:
    """The moved piece now attacks two or more enemy pieces, each of which
    is the king, more valuable than the moved piece, or undefended; and at
    least one of them is attacked by it for the first time (a piece that
    already attacked both from its old square created no fork).
    """
    moved_piece = board_after.piece_at(move.to_square)
    if moved_piece is None:
        return False
    enemy = not mover_color
    moved_val = _PIECE_VALUE[moved_piece.piece_type]
    valuable: list[chess.Square] = []
    for sq in board_after.attacks(move.to_square):
        piece = board_after.piece_at(sq)
        if piece is None or piece.color != enemy:
            continue
        if (
            piece.piece_type == chess.KING
            or _PIECE_VALUE[piece.piece_type] > moved_val
            or not board_after.attackers(enemy, sq)
        ):
            valuable.append(sq)
    if len(valuable) < 2:
        return False
    attacked_before = board_before.attacks(move.from_square)
    return any(sq not in attacked_before for sq in valuable)


def _line_pairs(
    board: chess.Board, sq: chess.Square, enemy: chess.Color,
) -> list[tuple[chess.Square, chess.Square, str]]:
    """The pins and skewers the slider on ``sq`` holds on ``board``: per
    direction, the first two pieces on its line when both are ``enemy``
    pieces of different value, as ``(front, back, PIN or SKEWER)``."""
    piece = board.piece_at(sq)
    if piece is None or piece.piece_type not in (chess.BISHOP, chess.ROOK, chess.QUEEN):
        return []
    deltas: list[tuple[int, int]] = []
    if piece.piece_type in (chess.BISHOP, chess.QUEEN):
        deltas.extend(_DIAGONALS)
    if piece.piece_type in (chess.ROOK, chess.QUEEN):
        deltas.extend(_ORTHOGONALS)

    file, rank = chess.square_file(sq), chess.square_rank(sq)
    out: list[tuple[chess.Square, chess.Square, str]] = []
    for df, dr in deltas:
        first: chess.Piece | None = None
        first_sq: chess.Square | None = None
        f, r = file + df, rank + dr
        while 0 <= f < 8 and 0 <= r < 8:
            test_sq = chess.square(f, r)
            found = board.piece_at(test_sq)
            if found is not None:
                if found.color != enemy:
                    break  # a friendly piece blocks the line
                if first is None:
                    first, first_sq = found, test_sq
                else:
                    assert first_sq is not None
                    front_val = _PIECE_VALUE[first.piece_type]
                    back_val = _PIECE_VALUE[found.piece_type]
                    if found.piece_type == chess.KING or back_val > front_val:
                        out.append((first_sq, test_sq, PIN))  # absolute or relative pin
                    elif front_val > back_val:
                        out.append((first_sq, test_sq, SKEWER))
                    break
            f += df
            r += dr
    return out


def _pin_or_skewer(
    board_before: chess.Board,
    board_after: chess.Board,
    move: chess.Move,
    mover_color: chess.Color,
) -> str | None:
    """Does the moved sliding piece create a line that ties an enemy piece
    to a more valuable enemy piece behind it (pin) or a less valuable one
    behind a more valuable one (skewer)? A line the same piece already held
    from its old square (it slid along the pin line, say) is not new.
    """
    enemy = not mover_color
    before = {(front, back) for front, back, _ in _line_pairs(board_before, move.from_square, enemy)}
    for front, back, kind in _line_pairs(board_after, move.to_square, enemy):
        if (front, back) not in before:
            return kind
    return None


def _is_discovered_attack(
    board_after: chess.Board,
    move: chess.Move,
    mover_color: chess.Color,
) -> bool:
    """Moving the piece off its square uncovered an attack by a *different*
    friendly slider on an enemy piece (not a pawn).

    The moving piece itself never counts as the uncovered slider: when it
    lands on the line behind its old square it is still the piece in front,
    and when it lands on the line ahead it still blocks. Castling moves two
    pieces and is not checked (the caller skips it).
    """
    from_sq, to_sq = move.from_square, move.to_square
    enemy = not mover_color
    file_from, rank_from = chess.square_file(from_sq), chess.square_rank(from_sq)

    for df, dr in _DIAGONALS + _ORTHOGONALS:
        # Walk back from ``from_sq`` to find the friendly slider that was
        # blocked, then forward to find the enemy piece it now attacks.
        attacker_sq: chess.Square | None = None
        f, r = file_from - df, rank_from - dr
        while 0 <= f < 8 and 0 <= r < 8:
            sq = chess.square(f, r)
            if sq == to_sq:
                break  # the moving piece retreated onto the line: nothing uncovered
            piece = board_after.piece_at(sq)
            if piece is not None:
                if piece.color == mover_color and _slides_along(piece.piece_type, df, dr):
                    attacker_sq = sq
                break
            f -= df
            r -= dr
        if attacker_sq is None:
            continue

        f, r = file_from + df, rank_from + dr
        while 0 <= f < 8 and 0 <= r < 8:
            sq = chess.square(f, r)
            if sq == to_sq:
                break  # the moving piece landed further along: still blocking
            piece = board_after.piece_at(sq)
            if piece is not None:
                if piece.color == enemy and piece.piece_type != chess.PAWN:
                    return True
                break
            f += df
            r += dr
    return False


def _slides_along(piece_type: chess.PieceType, df: int, dr: int) -> bool:
    diagonal = df != 0 and dr != 0
    if diagonal:
        return piece_type in (chess.BISHOP, chess.QUEEN)
    return piece_type in (chess.ROOK, chess.QUEEN)


def _is_removal_of_defender(
    board_before: chess.Board,
    board_after: chess.Board,
    captured_sq: chess.Square,
    captured_piece: chess.Piece,
    mover_color: chess.Color,
    pv_moves: list[chess.Move],
) -> bool:
    """The captured piece was defending an enemy piece that is now attacked
    and has no defender left.

    The protectees are the enemy pieces the *captured* piece guarded, read
    from its own attacks on the board before the capture (not the attacks of
    the piece that took it, which moves differently). A protectee counts
    when, after the capture, at least one of our pieces attacks it, no enemy
    piece defends it, and it is worth at least as much as the captured
    defender (otherwise taking the defender was just a trade).
    """
    if len(pv_moves) < 2:
        return False
    if board_after.piece_at(captured_sq) is None:
        return False
    enemy = not mover_color
    for sq in board_before.attacks(captured_sq):
        target = board_after.piece_at(sq)
        if target is None or target.color != enemy or target.piece_type == chess.KING:
            continue
        if board_after.attackers(enemy, sq):
            continue  # still defended
        if not board_after.attackers(mover_color, sq):
            continue
        if _PIECE_VALUE[target.piece_type] >= _PIECE_VALUE[captured_piece.piece_type]:
            return True
    return False


def _is_back_rank_mate(
    board_before: chess.Board, move: chess.Move, eval_mate: int | None
) -> bool:
    """Heuristic: short forced mate *for the side to move* by a rook/queen
    landing on the enemy back rank, with the enemy king on its back rank
    and pawns blocking its escape. ``eval_mate`` is from White's point of
    view; a mate against the mover does not count.
    """
    if eval_mate is None:
        return False
    mover_color = board_before.turn
    mover_mate = eval_mate if mover_color == chess.WHITE else -eval_mate
    if mover_mate <= 0 or mover_mate > 3:
        return False
    enemy = not mover_color
    enemy_king_sq = board_before.king(enemy)
    if enemy_king_sq is None:
        return False
    back_rank = 0 if enemy == chess.WHITE else 7
    if chess.square_rank(enemy_king_sq) != back_rank:
        return False

    # The move's target square is on the back rank, with a rook or queen.
    moving_piece = board_before.piece_at(move.from_square)
    if moving_piece is None or moving_piece.piece_type not in (chess.ROOK, chess.QUEEN):
        return False
    if chess.square_rank(move.to_square) != back_rank:
        return False

    # The king's escape squares on rank-from-back are blocked by own pawns.
    escape_rank = 1 if enemy == chess.WHITE else 6
    king_file = chess.square_file(enemy_king_sq)
    escape_files = [f for f in (king_file - 1, king_file, king_file + 1) if 0 <= f < 8]
    for f in escape_files:
        sq = chess.square(f, escape_rank)
        p = board_before.piece_at(sq)
        if p is None or p.color != enemy or p.piece_type != chess.PAWN:
            return False
    return True


def _is_smothered_mate(board_after: chess.Board, move: chess.Move) -> bool:
    """The moved knight itself gives checkmate, and every square next to the
    mated king is taken by the king's own pieces (it is smothered).

    A knight move that uncovers a mate by another piece, or a knight mate
    where the king's flight squares are merely covered, is not smothered.
    """
    moved_piece = board_after.piece_at(move.to_square)
    if moved_piece is None or moved_piece.piece_type != chess.KNIGHT:
        return False
    if move.to_square not in board_after.checkers():
        return False
    if not board_after.is_checkmate():
        return False
    mated = board_after.turn
    king_sq = board_after.king(mated)
    if king_sq is None:
        return False
    for sq in chess.SquareSet(chess.BB_KING_ATTACKS[king_sq]):
        neighbour = board_after.piece_at(sq)
        if neighbour is None or neighbour.color != mated:
            return False
    return True


def _is_trapped_piece(
    board_before: chess.Board,
    board_after: chess.Board,
    move: chess.Move,
    mover_color: chess.Color,
    pv_moves: list[chess.Move],
) -> bool:
    """The best move attacks an enemy piece (knight or more, not the king)
    that it did not attack before, the piece has no safe square to go to,
    and the engine's line then wins it.

    The attack must be a real threat: the piece is undefended or worth at
    least a pawn more than the attacker. Taking a piece that was already
    attacked (the old rule) is a capture, not a trap; and a piece that
    can't move because its king is in check is not trapped either.
    """
    attacker = board_after.piece_at(move.to_square)
    if attacker is None:
        return False
    if board_after.is_check():
        # A piece that can't move because its king is in check is attacked
        # with check (a fork, usually), not trapped.
        return False
    enemy = not mover_color
    attacked_before = board_before.attacks(move.from_square)
    for target_sq in board_after.attacks(move.to_square):
        target = board_after.piece_at(target_sq)
        if target is None or target.color != enemy:
            continue
        if target.piece_type in (chess.KING, chess.PAWN):
            continue
        if target_sq in attacked_before:
            continue
        if board_after.attackers(enemy, target_sq) and not _worth_more(
            target.piece_type, attacker.piece_type,
        ):
            continue  # defended and not worth more than the attacker: no threat
        if not _has_safe_square(board_after, target_sq) and _line_wins(
            board_after, pv_moves, target.piece_type,
        ):
            return True
    return False


def _worth_more(a: chess.PieceType, b: chess.PieceType) -> bool:
    """``a`` is worth at least a pawn more than ``b`` (a knight and a
    bishop count as equal)."""
    return _PIECE_VALUE[a] - _PIECE_VALUE[b] >= _PIECE_VALUE[chess.PAWN]


def _has_safe_square(board: chess.Board, target_sq: chess.Square) -> bool:
    """The piece on ``target_sq`` (its side to move on ``board``) can move
    to a square where it is not attacked, or is defended against attackers
    that are all worth at least as much as it."""
    piece = board.piece_at(target_sq)
    if piece is None:
        return True
    for escape in [m for m in board.legal_moves if m.from_square == target_sq]:
        board.push(escape)
        try:
            new_sq = escape.to_square
            attackers = board.attackers(not piece.color, new_sq)
            if not attackers:
                return True
            if board.attackers(piece.color, new_sq):
                min_attacker = min(
                    _PIECE_VALUE[p.piece_type]
                    for a in attackers if (p := board.piece_at(a)) is not None
                )
                if min_attacker >= _PIECE_VALUE[piece.piece_type]:
                    return True
        finally:
            board.pop()
    return False


def _line_wins(
    board_after: chess.Board, pv_moves: list[chess.Move], piece_type: chess.PieceType,
) -> bool:
    """The engine's line (best move, reply, our next move) ends with our
    capture of a piece of ``piece_type`` that wins material: the capturing
    piece can't be taken back, or is worth at least a pawn less than what
    it took."""
    if len(pv_moves) < 3:
        return False
    test = board_after.copy(stack=False)
    reply, ours = pv_moves[1], pv_moves[2]
    if reply not in test.legal_moves:
        return False
    test.push(reply)
    if ours not in test.legal_moves:
        return False
    captured = test.piece_at(ours.to_square)
    capturer = test.piece_at(ours.from_square)
    if captured is None or capturer is None:
        return False
    if captured.color == test.turn or captured.piece_type != piece_type:
        return False
    test.push(ours)
    recapture = bool(test.attackers(test.turn, ours.to_square))
    return not recapture or _worth_more(piece_type, capturer.piece_type)


def _is_deflection(
    board_before: chess.Board,
    move: chess.Move,
    pv_moves: list[chess.Move],
) -> bool:
    """Best move is a check that pulls an enemy defender off a key square.
    PV pattern: [our check, the defender moves away, our capture of the
    piece it used to protect].

    The defender must actually leave its post: a reply that goes to the
    target square itself (a recapture) or still guards it is not a
    deflection, and the piece captured must be the one that was guarded.
    """
    if len(pv_moves) < 3:
        return False
    if not board_before.gives_check(move):
        return False

    enemy_reply = pv_moves[1]
    our_capture = pv_moves[2]

    test_board = board_before.copy(stack=False)
    enemy_color = not test_board.turn

    # Did the defender that's about to move actually defend the future
    # capture target? Snapshot defenders BEFORE pushing anything.
    target_sq = our_capture.to_square
    if enemy_reply.to_square == target_sq:
        return False
    defenders_before = test_board.attackers(enemy_color, target_sq)
    if enemy_reply.from_square not in defenders_before:
        return False

    target_piece = test_board.piece_at(target_sq)
    if target_piece is None or target_piece.color == test_board.turn:
        return False
    if _PIECE_VALUE[target_piece.piece_type] < _PIECE_VALUE[chess.KNIGHT]:
        return False

    # Walk the PV: our check, forced reply, our capture. If all three are
    # legal in sequence, the defender has left and the guarded piece is
    # still there to be taken, the deflection pattern holds.
    if move not in test_board.legal_moves:
        return False
    test_board.push(move)
    if enemy_reply not in test_board.legal_moves:
        return False
    test_board.push(enemy_reply)
    if enemy_reply.to_square in test_board.attackers(enemy_color, target_sq):
        return False  # the defender still guards the target from its new square
    if our_capture not in test_board.legal_moves:
        return False
    captured = test_board.piece_at(target_sq)
    return captured is not None and captured == target_piece
