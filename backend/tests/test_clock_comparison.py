"""Your clock against the opponents' (analytics/clock_comparison.py and its
endpoint), on made-up games."""

import uuid
from collections.abc import AsyncIterator, Sequence
from datetime import datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review.analytics.clock_comparison import get_clock_comparison
from chess_review.api.insights import router
from chess_review.models import Game, GameMove
from chess_review.util.time_control import clock_before_ms, move_times, parse_time_control

from test_recommendation_detectors import T0, _player, mem_session  # noqa: F401


async def timed_game(
    session: AsyncSession, pid: uuid.UUID, pos: uuid.UUID, *,
    control: str = "600+5", color: str = "white",
    user: Sequence[int] = (), opponent: Sequence[int] = (),
    day: int = 0, result: str = "win", time_class: str = "rapid", analyzed: bool = True,
    grades: dict[int, str] | None = None, evals: dict[int, int | None] | None = None,
    no_reading: Sequence[int] = (),
) -> Game:
    """A game from the seconds each side spent on its moves. ``grades`` and
    ``evals`` (White's point of view, before the move) go by ply; the plies
    in ``no_reading`` have no clock."""
    white, black = (user, opponent) if color == "white" else (opponent, user)
    plies = len(white) + len(black)
    assert len(white) - len(black) in (0, 1)
    tc = parse_time_control(control)
    assert tc is not None
    left = [tc.base_seconds * 1000] * 2
    clocks: list[int | None] = []
    for i in range(plies):
        seconds = (white, black)[i % 2][i // 2]
        left[i % 2] += tc.increment_seconds * 1000 - seconds * 1000
        clocks.append(None if i + 1 in no_reading else left[i % 2])
    spent = move_times(clocks, control)
    game = Game(
        player_id=pid, provider="chesscom", provider_game_id=str(uuid.uuid4()), pgn="",
        white_username="w", black_username="b", user_color=color, result="*", user_result=result,
        time_control=control, time_class=time_class, played_at=T0 + timedelta(days=day),
        ply_count=plies, analyzed_at=T0 if analyzed else None,
    )
    session.add(game)
    await session.flush()
    for i in range(plies):
        ply = i + 1
        session.add(GameMove(
            game_id=game.id, ply=ply, san=f"m{ply}", uci="a2a3",
            position_before_id=pos, position_after_id=pos,
            is_user_move=(ply % 2 == 1) == (color == "white"),
            clock_remaining_ms=clocks[i], time_spent_ms=spent[i],
            classification=(grades or {}).get(ply, "good"), phase="middlegame", cp_loss=0,
            eval_before_cp=(evals or {}).get(ply, 0), eval_after_cp=0,
        ))
    await session.flush()
    return game


def checkpoint(out: dict[str, Any], move: int) -> dict[str, Any]:
    (found,) = [c for c in out["checkpoints"] if c["move"] == move]
    return dict(found)


async def test_checkpoints_end_and_pace_for_both_colours(mem_session: AsyncSession) -> None:  # noqa: F811
    s = mem_session
    pid, pos = await _player(s)
    # Every move 25 s against 5 s, with 5 s increment: after 10 moves 6:40
    # against 10:00. As White 12 moves each; as Black the opponent (White)
    # makes a 15th move that the user does not answer.
    await timed_game(s, pid, pos, user=[25] * 12, opponent=[5] * 12, day=1)
    await timed_game(s, pid, pos, color="black", user=[5] * 14, opponent=[15] * 15, day=2,
                     result="loss")
    out = await get_clock_comparison(s, pid, "rapid")

    assert (out["time_control"], out["chosen_by"], out["games"]) == ("600+5", "default", 2)
    assert out["pace"] == {"per_move_ms": 20_000, "moves": 40}
    ten = checkpoint(out, 10)
    assert ten == {
        "move": 10, "games": 2, "user_clock_ms": 500_000, "opponent_clock_ms": 550_000,
        "user_behind": 1, "even_pace_ms": 450_000,
    }
    # White made a 15th move, Black did not: not a game at that checkpoint.
    assert checkpoint(out, 15) == {
        "move": 15, "games": 0, "user_clock_ms": None, "opponent_clock_ms": None,
        "user_behind": 0, "even_pace_ms": 375_000,
    }
    assert [c["even_pace_ms"] for c in out["checkpoints"]] == [450_000, 375_000, 300_000, 150_000]
    # 600 - 12 * 20 = 360 and 600 at the end; 600 and 600 - 15 * 10 = 450.
    assert out["end"] == {
        "games": 2, "user_clock_ms": 480_000, "opponent_clock_ms": 525_000, "user_behind": 1,
    }
    # Oldest first; one side's clock alone where only it made the move.
    first, second = out["history"]
    assert (first["user_result"], second["user_result"]) == ("win", "loss")
    assert first["clocks"][0] == {
        "move": 10, "user_clock_ms": 400_000, "opponent_clock_ms": 600_000,
    }
    assert second["clocks"][1] == {
        "move": 15, "user_clock_ms": None, "opponent_clock_ms": 450_000,
    }


async def test_equal_clocks_are_not_less_time(mem_session: AsyncSession) -> None:  # noqa: F811
    s = mem_session
    pid, pos = await _player(s)
    await timed_game(s, pid, pos, user=[10] * 10, opponent=[10] * 10)
    out = await get_clock_comparison(s, pid, "rapid")
    assert checkpoint(out, 10)["user_behind"] == 0
    assert out["end"]["user_behind"] == 0


async def test_time_per_move_blocks_shares_and_error_rate(mem_session: AsyncSession) -> None:  # noqa: F811
    s = mem_session
    pid, pos = await _player(s)
    # The user is Black, 32 moves; the block edges each get their own time.
    user = [1] * 5 + [2] * 5 + [3] * 5 + [4] * 5 + [5] * 10 + [6] * 2
    await timed_game(
        s, pid, pos, control="600", color="black", user=user, opponent=[2] * 32,
        # Two errors of the user (even plies), one of the opponent.
        grades={10: "blunder", 20: "miss", 21: "mistake", 22: "inaccuracy"},
    )
    out = (await get_clock_comparison(s, pid, "rapid"))["time_per_move"]
    assert [(b["from_move"], b["to_move"]) for b in out["blocks"]] == [
        (1, 5), (6, 10), (11, 15), (16, 20), (21, 30), (31, None),
    ]
    assert [b["user"]["moves"] for b in out["blocks"]] == [5, 5, 5, 5, 10, 2]
    assert [b["user"]["avg_spent_ms"] for b in out["blocks"]] == [
        1_000, 2_000, 3_000, 4_000, 5_000, 6_000,
    ]
    total = sum(user)
    assert out["blocks"][4]["user"]["share_of_time"] == round(50 / total, 4)
    assert [b["opponent"]["moves"] for b in out["blocks"]] == [5, 5, 5, 5, 10, 2]
    assert out["user"] == {
        "moves": 32, "avg_spent_ms": round(total * 1000 / 32), "errors": 2,
        "error_rate": round(2 / 32, 4),
    }
    assert (out["opponent"]["errors"], out["opponent"]["avg_spent_ms"]) == (1, 2_000)


async def test_low_clock_counts_games_not_moves(mem_session: AsyncSession) -> None:  # noqa: F811
    s = mem_session
    pid, pos = await _player(s)
    # 1:00 left is exactly a tenth of 10 minutes: not under it.
    await timed_game(s, pid, pos, control="600", user=[90] * 6, opponent=[91] * 6, day=1)
    await timed_game(s, pid, pos, control="600", user=[95] * 6, opponent=[1] * 6, day=2)
    low = (await get_clock_comparison(s, pid, "rapid"))["low_clock"]
    assert low == {"threshold_ms": 60_000, "user_games": 1, "opponent_games": 1}


async def test_long_thinks_threshold_errors_and_decided(mem_session: AsyncSession) -> None:  # noqa: F811
    s = mem_session
    pid, pos = await _player(s)
    older = await timed_game(
        s, pid, pos, day=1, result="loss",
        # Moves of the user (White, plies 1, 3, 5, ...): 60 s is long, 59 is not.
        user=[60, 59, 61, 62, 63, 64], opponent=[5, 70, 5, 5, 5, 5],
        grades={3: "blunder", 4: "mistake", 5: "mistake", 7: "blunder"},
        # Ply 7: an error in a decided position; ply 9: decided against the
        # user (White's point of view); ply 11: no evaluation.
        evals={7: 500, 9: -900, 11: None},
    )
    newer = await timed_game(
        s, pid, pos, day=2, color="black",
        user=[5, 5, 100, 5, 5], opponent=[5] * 5, evals={6: -499},
    )
    latest = await timed_game(
        s, pid, pos, day=3, color="black",
        user=[5, 80, 5, 5, 5], opponent=[5] * 5, evals={4: 9_970},
    )
    out = (await get_clock_comparison(s, pid, "rapid"))["long_thinks"]
    assert (out["threshold_ms"], out["decided_cp"]) == (60_000, 500)
    user_total = 60 + 59 + 61 + 62 + 63 + 64 + 120 + 100
    user_long = 60 + 61 + 62 + 63 + 64 + 100 + 80
    assert out["user"] == {
        "moves": 7, "share_of_moves": round(7 / 16, 4),
        "share_of_time": round(user_long / user_total, 4), "errors": 2, "decided": 3,
    }
    assert out["opponent"] == {
        "moves": 1, "share_of_moves": round(1 / 16, 4),
        "share_of_time": round(70 / 145, 4), "errors": 1,
    }
    # Newest game first; the plain long thinks (plies 1 and 11, and the one
    # at -4.99) are no examples.
    assert [(e["game_id"], e["ply"], e["reason"]) for e in out["examples"]] == [
        (str(latest.id), 4, "decided"),
        (str(older.id), 5, "error"), (str(older.id), 7, "error"), (str(older.id), 9, "decided"),
    ]
    assert str(newer.id) not in {e["game_id"] for e in out["examples"]}
    card = out["examples"][1]
    # 600 - 60 + 5 - 59 + 5 = 491 s before the third move.
    assert (card["clock_before_ms"], card["time_spent_ms"]) == (491_000, 61_000)
    assert (card["san"], card["classification"], card["user_result"]) == ("m5", "mistake", "loss")
    # Mate for White in the opponent's favour: the user's point of view.
    assert out["examples"][0]["user_eval_before"] == -9_970


async def test_examples_are_limited(mem_session: AsyncSession) -> None:  # noqa: F811
    s = mem_session
    pid, pos = await _player(s)
    for day in range(3):
        await timed_game(s, pid, pos, control="1800", user=[200] * 6, opponent=[5] * 6, day=day,
                         grades={p: "mistake" for p in range(1, 12, 2)})
    out = (await get_clock_comparison(s, pid, "rapid"))["long_thinks"]
    assert (out["user"]["moves"], len(out["examples"])) == (18, 12)
    assert out["examples"][0]["played_at"].startswith("2026-01-07")


async def test_game_without_evaluations_still_counts(mem_session: AsyncSession) -> None:  # noqa: F811
    s = mem_session
    pid, pos = await _player(s)
    await timed_game(s, pid, pos, user=[70] * 5, opponent=[5] * 5,
                     evals={p: None for p in range(1, 11)})
    out = await get_clock_comparison(s, pid, "rapid")
    assert out["games"] == 1
    assert (out["long_thinks"]["user"]["moves"], out["long_thinks"]["user"]["decided"]) == (5, 0)
    assert out["long_thinks"]["examples"] == []


async def test_left_out_games_by_reason(mem_session: AsyncSession) -> None:  # noqa: F811
    s = mem_session
    pid, pos = await _player(s)
    await timed_game(s, pid, pos, user=[5] * 5, opponent=[5] * 5)
    # White left after one move: Black, the user, never moved. And nobody did.
    await timed_game(s, pid, pos, color="black", user=[], opponent=[5])
    await timed_game(s, pid, pos)
    # One ply short of five moves each.
    await timed_game(s, pid, pos, user=[5] * 5, opponent=[5] * 4)
    await timed_game(s, pid, pos, user=[5] * 6, opponent=[5] * 6, no_reading=range(1, 13))
    # Not analysed, and another tempo: not part of this at all.
    await timed_game(s, pid, pos, user=[5] * 6, opponent=[5] * 6, analyzed=False)
    await timed_game(s, pid, pos, user=[5] * 6, opponent=[5] * 6, time_class="blitz")
    out = await get_clock_comparison(s, pid, "rapid")
    assert out["games"] == 1
    assert out["skipped"] == {"too_short": 3, "no_clock": 1, "total": 4}
    assert out["controls"] == [{"time_control": "600+5", "games": 1}]
    assert len(out["history"]) == 1


async def test_a_reading_missing_halfway_only_misses_that_checkpoint(
    mem_session: AsyncSession,  # noqa: F811
) -> None:
    s = mem_session
    pid, pos = await _player(s)
    # No reading at White's 10th move (ply 19).
    await timed_game(s, pid, pos, user=[5] * 16, opponent=[5] * 16, no_reading=[19])
    out = await get_clock_comparison(s, pid, "rapid")
    assert (out["games"], out["end"]["games"]) == (1, 1)
    assert [c["games"] for c in out["checkpoints"]] == [0, 1, 0, 0]
    # The time of that move and of the next is unknown.
    assert out["time_per_move"]["user"]["moves"] == 14
    assert out["time_per_move"]["opponent"]["moves"] == 16


async def test_one_control_however_it_is_written(mem_session: AsyncSession) -> None:  # noqa: F811
    s = mem_session
    pid, pos = await _player(s)
    await timed_game(s, pid, pos, control="600", user=[5] * 5, opponent=[5] * 5, day=1)
    await timed_game(s, pid, pos, control="600+0", user=[5] * 5, opponent=[5] * 5, day=2)
    await timed_game(s, pid, pos, control="600+5", user=[5] * 5, opponent=[5] * 5, day=3)
    for asked in ("600", "600+0"):
        out = await get_clock_comparison(s, pid, "rapid", time_control=asked)
        assert (out["time_control"], out["chosen_by"], out["games"]) == ("600", "request", 2)
    assert out["controls"] == [
        {"time_control": "600", "games": 2}, {"time_control": "600+5", "games": 1},
    ]


async def test_default_control(mem_session: AsyncSession) -> None:  # noqa: F811
    s = mem_session
    pid, pos = await _player(s)
    moves: dict[str, Any] = {"user": [5] * 5, "opponent": [5] * 5}

    async def default(since: datetime | None = None) -> str | None:
        out = await get_clock_comparison(s, pid, "rapid", since=since)
        return out["time_control"]  # type: ignore[no-any-return]

    # No control with five games: the one with the most, the most recently
    # played on a tie.
    for day in (1, 2):
        await timed_game(s, pid, pos, control="900+10", day=day, **moves)
    await timed_game(s, pid, pos, control="1800", day=9, **moves)
    assert await default() == "900+10"
    await timed_game(s, pid, pos, control="1800", day=3, **moves)
    assert await default() == "1800"
    # Five games, the last on day 5: the only one with enough.
    for day in range(1, 6):
        await timed_game(s, pid, pos, control="600", day=day, **moves)
    assert await default() == "600"
    # A second one with enough, played later though less often; a later game
    # that is not usable does not count as played.
    for day in (4, 5, 6, 7):
        await timed_game(s, pid, pos, control="900+10", day=day, **moves)
    assert await default() == "900+10"
    for day in (0, 0, 0, 0):
        await timed_game(s, pid, pos, control="600", day=day, **moves)
    await timed_game(s, pid, pos, control="600", day=20, user=[5], opponent=[5])
    assert await default() == "900+10"
    # Within a range only its games count.
    assert await default(since=T0 + timedelta(days=8)) == "1800"


async def test_unknown_control_falls_back(mem_session: AsyncSession) -> None:  # noqa: F811
    s = mem_session
    pid, pos = await _player(s)
    await timed_game(s, pid, pos, user=[5] * 5, opponent=[5] * 5)
    # Played, but without a usable game.
    await timed_game(s, pid, pos, control="1800", user=[5], opponent=[5])
    for asked in ("60", "1800", "0+1"):
        out = await get_clock_comparison(s, pid, "rapid", time_control=asked)
        assert (out["time_control"], out["chosen_by"]) == ("600+5", "default")


async def test_without_usable_games(mem_session: AsyncSession) -> None:  # noqa: F811
    s = mem_session
    pid, pos = await _player(s)
    await timed_game(s, pid, pos, user=[5], opponent=[5])
    out = await get_clock_comparison(s, pid, "rapid", time_control="600+5")
    assert (out["time_control"], out["chosen_by"], out["games"]) == (None, None, 0)
    assert (out["controls"], out["checkpoints"], out["history"]) == ([], [], [])
    assert (out["end"], out["low_clock"], out["time_per_move"], out["long_thinks"]) == (None,) * 4
    assert out["skipped"]["too_short"] == 1
    assert (await get_clock_comparison(s, pid, "bullet"))["skipped"]["total"] == 0


async def test_history_keeps_the_most_recent_games(mem_session: AsyncSession) -> None:  # noqa: F811
    s = mem_session
    pid, pos = await _player(s)
    for day in range(53):
        await timed_game(s, pid, pos, user=[5] * 5, opponent=[5] * 5, day=day)
    out = await get_clock_comparison(s, pid, "rapid")
    played = [h["played_at"] for h in out["history"]]
    assert (out["games"], len(played)) == (53, 50)
    assert played == sorted(played)
    assert played[0].startswith("2026-01-08")


def test_clock_before_is_the_previous_reading() -> None:
    control = parse_time_control("600+5")
    assert control is not None
    clocks = [595_000, 600_000, 540_000]
    spent = move_times(clocks, "600+5")[2]
    assert spent is not None
    assert clock_before_ms(clocks[2], spent, control) == clocks[0]


# --- the endpoint --------------------------------------------------------------------------

@pytest.fixture
async def http(app_db: None) -> AsyncIterator[httpx.AsyncClient]:
    app = FastAPI()
    app.include_router(router, prefix="/api")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        yield client


async def test_endpoint(http: httpx.AsyncClient, session: AsyncSession) -> None:
    pid, pos = await _player(session)
    await timed_game(session, pid, pos, user=[20] * 10, opponent=[5] * 10)
    await timed_game(session, pid, pos, control="900+10", user=[5] * 5, opponent=[5] * 5, day=1)
    await session.commit()
    url = f"/api/players/{pid}/insights/clock-comparison"
    for params, control, chosen_by in (
        ({"time_class": "rapid", "time_control": "600+5"}, "600+5", "request"),
        ({"time_class": "rapid", "time_control": "600+5", "range": "all"}, "600+5", "request"),
        ({"time_class": "rapid", "time_control": "60"}, "900+10", "default"),
        ({"time_class": "rapid"}, "900+10", "default"),
        ({"time_class": "bullet"}, None, None),
    ):
        resp = await http.get(url, params=params)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert (body["time_control"], body["chosen_by"]) == (control, chosen_by)


@pytest.mark.parametrize("params", [
    {"time_class": "daily"}, {"range": "decade"}, {"time_control": "1/86400"},
    {"time_control": "600 5"}, {"time_control": "abc"}, {"time_control": ""},
    {"time_control": "1234567"}, {"time_control": "600+12345"}, {"time_control": "\u00b2"},
])
async def test_endpoint_rejects_bad_parameters(
    http: httpx.AsyncClient, session: AsyncSession, params: dict[str, str],
) -> None:
    pid, _pos = await _player(session)
    await session.commit()
    resp = await http.get(f"/api/players/{pid}/insights/clock-comparison", params=params)
    assert resp.status_code == 422, resp.text


async def test_endpoint_gives_404_for_an_unknown_player(http: httpx.AsyncClient) -> None:
    resp = await http.get(f"/api/players/{uuid.uuid4()}/insights/clock-comparison")
    assert resp.status_code == 404
