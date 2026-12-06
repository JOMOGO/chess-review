"""What the example cards and opening rows show: the evals around a move from
the user's point of view (so a loss that allows a mate reads as one), the
order of the worst moves in a phase, and an opening without a scored move
of the user's (no CPL rather than 0)."""

import uuid
from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from chess_review.analytics.common import mover_eval
from chess_review.analytics.motifs import get_motif_examples
from chess_review.analytics.openings_winrate import get_opening_stats
from chess_review.analytics.phase_split import get_phase_examples
from chess_review.models import Game, GameMove, MoveTactic

from test_recommendation_detectors import T0, _player, mem_session  # noqa: F401


def test_mover_eval_flips_for_black() -> None:
    assert mover_eval(150, 1) == 150
    assert mover_eval(150, 2) == -150
    # White mates in one after Black's move: Black allowed it.
    assert mover_eval(9990, 14) == -9990
    assert mover_eval(None, 3) is None


async def _game(
    s: AsyncSession, pid: uuid.UUID, pos: uuid.UUID, *, color: str, hours: int = 0,
    opening: str = "Test Opening",
) -> Game:
    g = Game(
        player_id=pid, provider="chesscom", provider_game_id=str(uuid.uuid4()), pgn="",
        white_username="w", black_username="b", user_color=color, result="*",
        user_result="loss", time_control="600", time_class="rapid", opening_name=opening,
        eco="B00", played_at=T0 + timedelta(hours=hours), ply_count=40, analyzed_at=T0,
    )
    s.add(g)
    await s.flush()
    return g


def _move(
    g: Game, pos: uuid.UUID, ply: int, *, before: int, after: int, loss: int, cls: str,
    user: bool = True, phase: str = "opening",
) -> GameMove:
    """A move with White-POV evals, as they are stored."""
    return GameMove(
        game_id=g.id, ply=ply, san=f"m{ply}", uci="a2a3", position_before_id=pos,
        position_after_id=pos, is_user_move=user, eval_before_cp=before,
        eval_after_cp=after, cp_loss=loss, classification=cls, phase=phase,
    )


async def test_phase_examples_carry_user_evals_and_sort_by_grade(
    mem_session: AsyncSession,  # noqa: F811
) -> None:
    s = mem_session
    pid, pos = await _player(s)
    g = await _game(s, pid, pos, color="black")
    s.add_all([
        # Black (the user) allows mate in one: -1.68 for White before,
        # White mates in one after (stored 9990).
        _move(g, pos, 14, before=-168, after=9990, loss=10158, cls="blunder"),
        # Already lost (+13.45 for White), then mated in seven: an
        # inaccuracy by the winning-chance rule, with a huge cp loss.
        _move(g, pos, 16, before=1345, after=9930, loss=8585, cls="inaccuracy"),
        # An ordinary eight-pawn blunder.
        _move(g, pos, 18, before=-479, after=350, loss=829, cls="blunder"),
        _move(g, pos, 20, before=0, after=200, loss=200, cls="mistake"),
        # Not the user's move: never listed.
        _move(g, pos, 21, before=0, after=-900, loss=900, cls="blunder", user=False),
    ])
    await s.flush()

    out = await get_phase_examples(s, pid, "opening")
    assert [(r["ply"], r["classification"]) for r in out] == [
        (14, "blunder"), (18, "blunder"), (20, "mistake"), (16, "inaccuracy"),
    ]
    first = out[0]
    assert (first["user_eval_before"], first["user_eval_after"]) == (168, -9990)
    assert (out[1]["user_eval_before"], out[1]["user_eval_after"]) == (479, -350)


async def test_motif_examples_carry_user_evals(mem_session: AsyncSession) -> None:  # noqa: F811
    s = mem_session
    pid, pos = await _player(s)
    g = await _game(s, pid, pos, color="white")
    m = _move(g, pos, 9, before=40, after=-9970, loss=10010, cls="blunder", phase="middlegame")
    s.add(m)
    await s.flush()
    s.add(MoveTactic(game_move_id=m.id, motif="fork"))
    await s.flush()

    (ex,) = await get_motif_examples(s, pid, "fork")
    assert (ex["user_eval_before"], ex["user_eval_after"]) == (40, -9970)


async def test_opening_without_a_scored_user_move_has_no_cpl(
    mem_session: AsyncSession,  # noqa: F811
) -> None:
    s = mem_session
    pid, pos = await _player(s)
    # As black: the game ended after White's first move, so the user never
    # moved; as white: one scored move without loss, a real 0.
    for i in range(2):
        g = await _game(s, pid, pos, color="black", hours=i)
        s.add(_move(g, pos, 1, before=20, after=20, loss=0, cls="best", user=False))
        w = await _game(s, pid, pos, color="white", hours=10 + i)
        s.add(_move(w, pos, 1, before=20, after=20, loss=0, cls="best"))
    await s.flush()

    rows = {r["color"]: r for r in await get_opening_stats(s, pid, min_games=1)}
    assert rows["black"]["games"] == 2 and rows["black"]["avg_cpl"] is None
    assert rows["white"]["avg_cpl"] == 0.0
