"""Which positions of a game the deep pass re-evaluates.

After the inventory pass every position of a game has an eval at
``inventory_depth``. The deep pass re-runs a selection of them deeper. This
module makes that selection from the inventory evals alone (no engine, no
database), so the analysis (``taskqueue/tasks.py``) and its tests use the
same rules.

Rules:

* A move is a candidate when White's winning chances (Lichess's curve,
  ``engine/scores.py``) differ by at least ``trigger_win_pct`` percentage
  points between the position before and the position after it. Winning
  chances saturate, so a swing inside an already decided position (+800 to
  +950, mate in 3 to mate in 5) is not a candidate; near equality the
  threshold works out at about 100 cp.
* A user move where the engine preferred another move, that is not a swing
  and where the user isn't already losing, is a "missed tactic" candidate
  (depth 14 may not see a tactic a deeper search finds). At most
  ``missed_tactic_max`` of them, the ones where the user stood best first.
* The deep pass works per move: a selected move gets both its positions
  re-evaluated, so its loss rests on two evals of the same kind. Positions
  that are already exact (tablebase, no legal moves) or already deep enough
  cost nothing and are not searched again.
* A forced-move position (one legal move) is never searched: its eval is
  the eval of the position after the forced move, so that position is
  searched in its place.
* With ``max_positions`` the number of positions to search per game is
  capped. Moves are taken in this order until the budget is used: the
  user's swings (largest first), the opponent's swings (largest first),
  then the missed-tactic candidates. A move that doesn't fit is skipped; a
  later, cheaper one (sharing a position already selected) may still fit.
* One follow-up round (``select_followup_positions``): a position searched
  deeper is shared with the neighbouring move. When that move now compares
  a deep eval with an inventory one and is a swing on those evals, its
  other position is searched as well, so its loss again rests on evals of
  the same kind.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from chess_review.engine.analysis_orchestrator import eval_to_cp
from chess_review.engine.scores import win_percent
from chess_review.util.uci import same_move

EvalEntry = dict[str, object]

# Below this the user counts as losing; missed-tactic candidates are only
# taken from positions the user isn't already losing (mover's point of view).
MISSED_TACTIC_MIN_CP = -100


@dataclass
class DeepSelection:
    # Positions to search, in game order (keeps the pinned engine's hash
    # table useful from one position to the next).
    positions: list[str] = field(default_factory=list)
    # Forced-move positions whose eval is derived after the deep pass from
    # the position after their only move: before id -> (after id, uci).
    derived: dict[str, tuple[str, str]] = field(default_factory=dict)
    # Plies of the selected moves.
    moves: list[int] = field(default_factory=list)
    # Candidate moves left out because of ``max_positions``.
    skipped_moves: int = 0


def _score(entry: EvalEntry) -> int:
    return eval_to_cp(entry.get("eval_cp"), entry.get("eval_mate"))  # type: ignore[arg-type]


def swing_win_pct(before: EvalEntry, after: EvalEntry) -> float:
    """Change in White's winning chances (percentage points) over a move."""
    return abs(win_percent(_score(before)) - win_percent(_score(after)))


def select_deep_positions(
    moves: Sequence[Any],
    evals: dict[str, EvalEntry],
    *,
    trigger_win_pct: float,
    missed_tactic_max: int,
    max_positions: int,
    is_done: Callable[[str], bool],
    forced: dict[str, tuple[str, str]],
) -> DeepSelection:
    """Pick the positions of one game for the deep pass.

    ``moves`` are ordered by ply and have ``ply``, ``uci``, ``is_user_move``,
    ``position_before_id``, ``position_after_id`` and
    ``position_before.fen_key``; ``evals`` maps
    ``str(position_id)`` to the inventory eval of every position.
    ``is_done(pid)`` says whether a position needs no deep search (exact, or
    already evaluated deep enough). ``forced`` maps each forced-move position
    of this game to ``(after id, uci)`` of its only move.
    ``max_positions <= 0`` means no cap.
    """
    swings_user: list[tuple[float, int]] = []
    swings_other: list[tuple[float, int]] = []
    missed: list[tuple[int, int]] = []
    for i, move in enumerate(moves):
        before = evals[str(move.position_before_id)]
        after = evals[str(move.position_after_id)]
        swing = swing_win_pct(before, after)
        if swing >= trigger_win_pct:
            (swings_user if move.is_user_move else swings_other).append((swing, i))
            continue
        if not move.is_user_move:
            continue
        best = str(before.get("best_move_uci") or "")
        # Read on the position: castling may be stored as king-takes-rook.
        if not best or same_move(move.position_before.fen_key, best, move.uci):
            continue
        sign = 1 if move.ply % 2 == 1 else -1
        mover_cp_before = sign * _score(before)
        if mover_cp_before < MISSED_TACTIC_MIN_CP:
            continue
        missed.append((mover_cp_before, i))

    # A missed-tactic candidate whose position before is already part of a
    # swing gets that position searched anyway; it doesn't take a slot.
    swing_positions = {
        str(pid)
        for _, i in swings_user + swings_other
        for pid in (moves[i].position_before_id, moves[i].position_after_id)
    }
    missed = [(cp, i) for cp, i in missed if str(moves[i].position_before_id) not in swing_positions]

    swings_user.sort(key=lambda s: (-s[0], s[1]))
    swings_other.sort(key=lambda s: (-s[0], s[1]))
    missed.sort(key=lambda s: (-s[0], s[1]))
    order = (
        [i for _, i in swings_user]
        + [i for _, i in swings_other]
        + [i for _, i in missed[:max(0, missed_tactic_max)]]
    )

    return _take_moves(
        moves, order, max_positions=max_positions, is_done=is_done, forced=forced,
    )


def select_followup_positions(
    moves: Sequence[Any],
    evals: dict[str, EvalEntry],
    *,
    trigger_win_pct: float,
    max_positions: int,
    is_done: Callable[[str], bool],
    forced: dict[str, tuple[str, str]],
) -> DeepSelection:
    """Second, last round of the deep pass, after the first one's results
    are in ``evals``.

    A position searched deeper in the first round is shared with the
    neighbouring move, which may not have been selected: that move's loss
    would then compare a deep eval with an inventory one. Such a move gets
    its other position searched too when, on the evals as they are now, it
    is a swing (``trigger_win_pct``). Only one extra round, so it can't run
    on along the game. ``max_positions`` is what is left of the per-game
    cap (``<= 0`` without a cap)."""
    mixed: list[tuple[float, int]] = []
    for i, move in enumerate(moves):
        before, after = str(move.position_before_id), str(move.position_after_id)
        if is_done(before) == is_done(after):
            continue
        swing = swing_win_pct(evals[before], evals[after])
        if swing >= trigger_win_pct:
            mixed.append((swing, i))
    if not mixed:
        return DeepSelection()
    user_first = sorted(mixed, key=lambda s: (not moves[s[1]].is_user_move, -s[0], s[1]))
    return _take_moves(
        moves, [i for _, i in user_first], max_positions=max_positions,
        is_done=is_done, forced=forced,
    )


def _take_moves(
    moves: Sequence[Any],
    order: list[int],
    *,
    max_positions: int,
    is_done: Callable[[str], bool],
    forced: dict[str, tuple[str, str]],
) -> DeepSelection:
    """Select the moves of ``order`` (indexes into ``moves``) in that order
    while the position budget lasts; see ``select_deep_positions``."""

    def searched_for(pid: str) -> str | None:
        """The position actually searched to evaluate ``pid`` (the end of a
        chain of forced moves), or None when nothing needs searching."""
        seen: set[str] = set()
        while pid in forced and pid not in seen:
            seen.add(pid)
            pid = forced[pid][0]
        if pid in seen or is_done(pid):
            return None
        return pid

    selected: set[str] = set()
    derived: dict[str, tuple[str, str]] = {}
    out = DeepSelection()
    for i in order:
        move = moves[i]
        ends = [str(move.position_before_id), str(move.position_after_id)]
        targets = {t for t in (searched_for(p) for p in ends) if t is not None}
        new = targets - selected
        if max_positions > 0 and len(selected) + len(new) > max_positions:
            out.skipped_moves += 1
            continue
        selected |= new
        out.moves.append(move.ply)
        for p in ends:
            # Every forced position on the way gets its eval re-derived.
            seen: set[str] = set()
            while p in forced and p not in seen:
                seen.add(p)
                derived[p] = forced[p]
                p = forced[p][0]

    order_in_game: list[str] = []
    seen_ids: set[str] = set()
    for move in moves:
        for pid in (str(move.position_before_id), str(move.position_after_id)):
            if pid in selected and pid not in seen_ids:
                seen_ids.add(pid)
                order_in_game.append(pid)
    out.positions = order_in_game
    out.derived = derived
    out.moves.sort()
    return out
