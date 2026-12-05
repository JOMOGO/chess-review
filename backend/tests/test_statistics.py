"""Derived statistics: capped CPL, games without a result, opening CPL per
(eco, name, colour)."""

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review.analytics import recommendations as rec
from chess_review.analytics.endgames import get_endgame_summary
from chess_review.analytics.opening_tree import build_opening_tree
from chess_review.analytics.openings_winrate import get_opening_stats
from chess_review.analytics.rating_performance import get_rating_performance
from chess_review.models import EndgameReach, Game, GameMove, MoveTactic

from conftest import make_game, make_player

_LINE = ["e4", "e5", "Nf3", "Nc6"]


async def _set_user_cp_loss(session: AsyncSession, game: Game, cp_loss: int) -> None:
    await session.execute(
        update(GameMove)
        .where(GameMove.game_id == game.id)
        .values(cp_loss=cp_loss, classification="good")
    )


# --- games without a result ---------------------------------------------------------

async def test_unknown_results_stay_out_of_rates_and_denominators(session: AsyncSession) -> None:
    player = await make_player(session)
    win = await make_game(session, player, _LINE, analyzed=True, user_result="win", opening_name="Italian")
    unknown = await make_game(session, player, _LINE, analyzed=True, user_result="unknown", opening_name="Italian")
    for g in (win, unknown):
        g.eco = "C50"
        await _set_user_cp_loss(session, g, 20)
    session.add(EndgameReach(game_id=win.id, entry_ply=3, bucket="KRvK", user_cp_at_entry=500, converted=True))
    session.add(EndgameReach(game_id=unknown.id, entry_ply=3, bucket="KRvK", user_cp_at_entry=500, converted=False))
    await session.commit()

    (bucket,) = await get_rating_performance(session, player.id)
    assert (bucket["games"], bucket["wins"], bucket["losses"], bucket["win_rate"]) == (1, 1, 0, 1.0)

    (opening,) = await get_opening_stats(session, player.id, min_games=1)
    assert (opening["games"], opening["wins"], opening["losses"], opening["win_rate"]) == (1, 1, 0, 1.0)

    split = await rec._color_split(session, player.id, None)
    assert (split["white"]["games"], split["white"]["win_rate"]) == (1, 1.0)

    (eg,) = await get_endgame_summary(session, player.id)
    assert (eg["reached"], eg["converted"]) == (1, 1)

    tree = await build_opening_tree(session, player.id, min_visits=1)
    assert tree[0]["visit_count"] == 2           # both games went through 1.e4
    assert tree[0]["score_rate"] == 1.0          # but only the win has an outcome


async def test_opening_without_decided_games_is_skipped(session: AsyncSession) -> None:
    player = await make_player(session)
    await make_game(session, player, _LINE, analyzed=True, user_result="unknown", opening_name="Italian")
    await session.commit()
    assert await get_opening_stats(session, player.id, min_games=0) == []


# --- opening CPL per (eco, name, colour) -----------------------------------------------

async def test_opening_cpl_is_grouped_by_eco_name_and_colour(session: AsyncSession) -> None:
    player = await make_player(session)
    for eco, cpl in (("C50", 10), ("C51", 90), (None, 40)):
        g = await make_game(session, player, _LINE, analyzed=True, opening_name="Italian")
        g.eco = eco
        await _set_user_cp_loss(session, g, cpl)
    black = await make_game(session, player, _LINE, analyzed=True, opening_name="Italian", user_color="black")
    black.eco = "C50"
    await _set_user_cp_loss(session, black, 200)
    await session.commit()

    stats = await get_opening_stats(session, player.id, min_games=1)
    by_key = {(o["eco"], o["color"]): o["avg_cpl"] for o in stats}
    assert by_key == {("C50", "white"): 10.0, ("C51", "white"): 90.0, (None, "white"): 40.0, ("C50", "black"): 200.0}


# --- CPL cap ----------------------------------------------------------------------

async def test_opening_tree_caps_cpl(session: AsyncSession) -> None:
    player = await make_player(session)
    g = await make_game(session, player, _LINE, analyzed=True)
    await _set_user_cp_loss(session, g, 9990)   # a missed mate
    await session.commit()
    tree = await build_opening_tree(session, player.id, min_visits=1)
    assert tree[0]["avg_cp_loss"] == 1000.0
    assert tree[0]["total_cp_loss"] == 1000


async def test_tactic_blindspot_caps_cpl(session: AsyncSession) -> None:
    player = await make_player(session)
    for _ in range(10):
        g = await make_game(session, player, _LINE, analyzed=True)
        await _set_user_cp_loss(session, g, 9990)
        first = (await session.execute(
            select(GameMove.id).where(GameMove.game_id == g.id, GameMove.ply == 1)
        )).scalar_one()
        session.add(MoveTactic(game_move_id=first, motif="fork"))
    await session.commit()
    (out,) = await rec._detect_tactic_blindspot(session, player.id, since=None)
    assert out["evidence"]["avg_cp_loss"] == 1000


def test_capped_cpl_helpers() -> None:
    from chess_review.analytics.common import CPL_CAP, capped_cpl

    assert CPL_CAP == 1000
    assert capped_cpl(250) == 250
    assert capped_cpl(9990) == 1000
