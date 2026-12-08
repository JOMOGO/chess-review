"""Lichess as a source, variants and set-up positions, per-player
deduplication. Made-up usernames and short home-made games; no network
(respx), no Stockfish."""

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import datetime, timedelta, timezone
from typing import Any

import chess
import httpx
import pytest
import respx
from fastapi import FastAPI
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review import migrations
from chess_review.api import games as games_api
from chess_review.api import players as players_api
from chess_review.db import async_session, engine as app_engine
from chess_review.ingestion import lichess, pgn_parser
from chess_review.ingestion import termination as term
from chess_review.ingestion.chesscom import BASE_URL as CHESSCOM_URL
from chess_review.ingestion.chesscom import ChessComClient
from chess_review.ingestion.lichess import (
    BASE_URL,
    LIMITED_CHECK_MESSAGE,
    LIMITED_MESSAGE,
    LichessClient,
    LichessPlayerNotFoundError,
    LichessRateLimitedError,
    parse_lichess_game,
)
from chess_review.ingestion.pgn_parser import GameSkipped
from chess_review.ingestion.source import game_url
from chess_review.models import Game, ImportJob, Player, PlayerAccount
from chess_review.taskqueue import tasks
from chess_review.taskqueue.manager import JobState

from conftest import make_account, make_player, set_watermark

USER = "TestPlayer"
OTHER = "SecondPlayer"
OPP = "opponent1"

NOW = datetime.now(timezone.utc)


def _ms(ts: datetime) -> int:
    return int(ts.timestamp() * 1000)


def _clk(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600}:{(s % 3600) // 60:02d}:{s % 60:02d}"


def _movetext(sans: list[str], clocks: list[float] | None = None) -> str:
    board = chess.Board()
    parts = []
    for i, san in enumerate(sans):
        board.push(board.parse_san(san))
        number = f"{i // 2 + 1}." if i % 2 == 0 else f"{i // 2 + 1}..."
        clock = f" {{ [%clk {_clk(clocks[i])}] }}" if clocks else ""
        parts.append(f"{number} {san}{clock}")
    return " ".join(parts)


def _pgn(
    game_id: str, sans: list[str], *, white: str, black: str, result: str = "1-0",
    tc: str = "180+2", clocks: list[float] | None = None, variant: str = "Standard",
    extra: str = "",
) -> str:
    return (
        f'[Event "Rated game"]\n[Site "https://lichess.org/{game_id}"]\n'
        f'[White "{white}"]\n[Black "{black}"]\n[Result "{result}"]\n'
        f'[GameId "{game_id}"]\n[UTCDate "2026.05.03"]\n[UTCTime "10:00:00"]\n'
        f'[WhiteElo "1500"]\n[BlackElo "1490"]\n[Variant "{variant}"]\n'
        f'[TimeControl "{tc}"]\n[ECO "C20"]\n[Opening "King\'s Pawn Game"]\n'
        f'[Termination "Normal"]\n{extra}\n{_movetext(sans, clocks)} {result}\n'
    )


def _game(
    game_id: str,
    sans: list[str] | None = None,
    *,
    created: datetime | None = None,
    speed: str = "blitz",
    clock: tuple[int, int] | None = (180, 2),
    days: int | None = None,
    status: str = "resign",
    winner: str | None = "white",
    white: str = USER,
    black: str = OPP,
    variant: str = "standard",
    clocks: list[float] | None = None,
    pgn: str | None = None,
    white_side: dict[str, Any] | None = None,
    black_side: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """One game as the export sends it with pgnInJson, clocks and opening."""
    sans = sans or ["e4", "e5", "Nf3", "Nc6"]
    created = created or NOW - timedelta(days=2)
    result = {"white": "1-0", "black": "0-1"}.get(winner or "", "1/2-1/2")
    tc = f"{clock[0]}+{clock[1]}" if clock else "-"
    raw: dict[str, Any] = {
        "id": game_id,
        "rated": True,
        "variant": variant,
        "speed": speed,
        "perf": speed,
        "createdAt": _ms(created),
        "lastMoveAt": _ms(created + timedelta(minutes=10)),
        "status": status,
        "source": "pool",
        "players": {
            "white": white_side if white_side is not None else {
                "user": {"name": white, "id": white.lower()}, "rating": 1500, "ratingDiff": 6,
            },
            "black": black_side if black_side is not None else {
                "user": {"name": black, "id": black.lower()}, "rating": 1490, "ratingDiff": -6,
            },
        },
        "opening": {"eco": "C44", "name": "King's Knight Opening: Normal Variation", "ply": 4},
        "moves": " ".join(sans),
        "pgn": pgn if pgn is not None else _pgn(
            game_id, sans, white=white, black=black, result=result, tc=tc, clocks=clocks,
        ),
    }
    if winner:
        raw["winner"] = winner
    if clock:
        raw["clock"] = {"initial": clock[0], "increment": clock[1], "totalTime": clock[0] + 40 * clock[1]}
    if days:
        raw["daysPerTurn"] = days
    return raw


# --- conversion of one game ------------------------------------------------------------

@pytest.mark.parametrize(("speed", "clock", "days", "time_class", "time_control"), [
    ("ultraBullet", (15, 0), None, "bullet", "15"),
    ("bullet", (60, 0), None, "bullet", "60"),
    ("blitz", (180, 2), None, "blitz", "180+2"),
    ("rapid", (600, 5), None, "rapid", "600+5"),
    ("classical", (1800, 20), None, "classical", "1800+20"),
    ("correspondence", None, 3, "daily", "1/259200"),
    ("correspondence", None, None, "daily", "-"),
])
def test_every_speed_maps_to_a_tempo_and_time_control(
    speed: str, clock: tuple[int, int] | None, days: int | None,
    time_class: str, time_control: str,
) -> None:
    parsed = parse_lichess_game(_game("abcd1234", speed=speed, clock=clock, days=days), USER)
    assert parsed["time_class"] == time_class
    assert parsed["time_control"] == time_control
    assert parsed["provider_game_id"] == "abcd1234"
    # Ratings after the game (rating + ratingDiff), as chess.com stores them.
    assert (parsed["white_rating"], parsed["black_rating"]) == (1506, 1484)
    assert parsed["eco"] == "C44"
    # In chess.com's form (``pgn_parser.chesscom_style_opening_name``).
    assert parsed["opening_name"] == "Kings Knight Opening Normal Variation"


def test_played_at_is_the_last_move() -> None:
    created = datetime(2026, 5, 3, 10, 0, tzinfo=timezone.utc)
    parsed = parse_lichess_game(_game("abcd1234", created=created), USER)
    assert parsed["played_at"] == created + timedelta(minutes=10)


@pytest.mark.parametrize(("sans", "status", "winner", "expected"), [
    (["f3", "e5", "g4", "Qh4#"], "mate", "black", term.CHECKMATE),
    (["e4", "e5"], "resign", "white", term.RESIGNATION),
    (["e4", "e5"], "outoftime", "black", term.TIMEOUT),
    (["e4", "e5"], "outoftime", None, term.TIMEOUT_VS_INSUFFICIENT),
    (["e4", "e5"], "timeout", "white", term.ABANDONED),
    (["e4", "e5"], "draw", None, term.AGREEMENT),
    (["Nf3", "Nf6", "Ng1", "Ng8", "Nf3", "Nf6", "Ng1", "Ng8"], "draw", None, term.REPETITION),
    (["e4", "e5"], "insufficientMaterialClaim", None, term.INSUFFICIENT_MATERIAL),
    (["e4", "e5"], "cheat", "white", term.UNKNOWN),
    (["e4", "e5"], "unknownFinish", None, term.UNKNOWN),
])
def test_every_status_maps_to_a_termination(
    sans: list[str], status: str, winner: str | None, expected: str,
) -> None:
    parsed = parse_lichess_game(_game("abcd1234", sans, status=status, winner=winner), USER)
    assert parsed["termination"] == expected
    assert parsed["result"] == {"white": "1-0", "black": "0-1"}.get(winner or "", "1/2-1/2")


def test_draw_reasons_from_the_final_position() -> None:
    lone_kings = chess.Board("8/8/4k3/8/8/3K4/8/8 w - - 0 80")
    assert term.termination_from_lichess("draw", None, lone_kings) == term.INSUFFICIENT_MATERIAL
    fifty = chess.Board("8/8/4k3/8/8/3K4/R7/r7 w - - 100 120")
    assert term.termination_from_lichess("draw", None, fifty) == term.FIFTY_MOVE
    assert term.termination_from_lichess("stalemate", None, None) == term.STALEMATE
    assert term.termination_from_lichess("draw", None, None) == term.UNKNOWN
    assert term.termination_from_lichess("somethingNew", "white", None) == term.UNKNOWN


@pytest.mark.parametrize("target", ["testplayer", "TESTPLAYER", "TestPlayer"])
def test_username_is_matched_case_insensitively(target: str) -> None:
    as_white = parse_lichess_game(_game("abcd1234", winner="white"), target)
    assert (as_white["user_color"], as_white["user_result"]) == ("white", "win")
    as_black = parse_lichess_game(
        _game("abcd1235", white=OPP, black="testPLAYER", winner="white"), target,
    )
    assert (as_black["user_color"], as_black["user_result"]) == ("black", "loss")
    assert as_black["black_username"] == "testPLAYER"
    assert [m["is_user_move"] for m in as_black["moves"]] == [False, True, False, True]


def test_clock_readings_and_time_spent_with_increment() -> None:
    # 3+2: the clocks start after each side's first move (no increment for
    # it), later readings include the increment of that move.
    clocks = [180, 180, 175, 181, 170, 150]
    parsed = parse_lichess_game(
        _game("abcd1234", ["e4", "e5", "Nf3", "Nc6", "Bb5", "a6"], clocks=clocks), USER,
    )
    moves = parsed["moves"]
    assert [m["clock_remaining_ms"] for m in moves] == [c * 1000 for c in clocks]
    # 180 + 2 - 175 = 7 s; 180 + 2 - 181 = 1 s; 175 + 2 - 170 = 7 s; 181 + 2 - 150 = 33 s.
    assert [m["time_spent_ms"] for m in moves] == [0, 0, 7_000, 1_000, 7_000, 33_000]


def test_time_spent_without_increment_and_for_correspondence() -> None:
    clocks = [60, 60, 55.0, 58.0]
    blitz = parse_lichess_game(_game("abcd1234", clock=(60, 0), speed="bullet", clocks=clocks), USER)
    assert [m["time_spent_ms"] for m in blitz["moves"]] == [0, 0, 5_000, 2_000]
    corr = parse_lichess_game(
        _game("abcd1235", clock=None, days=2, speed="correspondence", clocks=[86400] * 4), USER,
    )
    assert all(m["time_spent_ms"] is None for m in corr["moves"])


def test_lichess_evaluations_in_the_pgn_are_ignored() -> None:
    pgn = (
        '[White "TestPlayer"]\n[Black "opponent1"]\n[Result "1-0"]\n[Variant "Standard"]\n\n'
        '1. e4 { [%eval 0.3] [%clk 0:03:00] } 1... e5 { [%eval 0.25] [%clk 0:03:00] } 1-0\n'
    )
    parsed = parse_lichess_game(_game("abcd1234", ["e4", "e5"], pgn=pgn), USER)
    assert parsed["ply_count"] == 2
    assert [m["clock_remaining_ms"] for m in parsed["moves"]] == [180_000, 180_000]


def test_opponent_without_an_account() -> None:
    ai_pgn = _pgn("abcd1234", ["e4", "e5"], white=USER, black="lichess AI level 3").replace(
        '[BlackElo "1490"]', '[BlackElo "?"]',
    )
    ai = parse_lichess_game(_game(
        "abcd1234", ["e4", "e5"], pgn=ai_pgn, black_side={"aiLevel": 3},
    ), USER)
    assert ai["black_username"] == "lichess AI level 3" and ai["black_rating"] is None
    pgn = _pgn("abcd1235", ["e4", "e5"], white=USER, black="?")
    unnamed_ai = parse_lichess_game(_game("abcd1235", ["e4", "e5"], pgn=pgn, black_side={"aiLevel": 5}), USER)
    assert unnamed_ai["black_username"] == "Stockfish level 5"
    anon = parse_lichess_game(_game("abcd1236", black="Anonymous", black_side={}), USER)
    assert anon["black_username"] == "Anonymous" and anon["user_color"] == "white"


@pytest.mark.parametrize(("changes", "reason"), [
    ({"status": "aborted"}, pgn_parser.SKIP_ABORTED),
    ({"status": "noStart"}, pgn_parser.SKIP_ABORTED),
    ({"variant": "chess960"}, pgn_parser.SKIP_VARIANT),
    ({"variant": "crazyhouse"}, pgn_parser.SKIP_VARIANT),
    ({"variant": "fromPosition"}, pgn_parser.SKIP_SETUP),
    ({"initialFen": "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"},
     pgn_parser.SKIP_SETUP),
    ({"pgn": ""}, pgn_parser.SKIP_UNREADABLE),
    ({"pgn": '[White "TestPlayer"]\n[Black "x"]\n\n1. e4 e5 2. Ke3 *\n'}, pgn_parser.SKIP_UNREADABLE),
    ({"pgn": '[White "a"]\n[Black "b"]\n\n1. e4 e5 *\n', "players": {"white": {}, "black": {}}},
     pgn_parser.SKIP_NOT_PLAYER),
])
def test_games_the_analysis_cannot_use_are_skipped(changes: dict[str, Any], reason: str) -> None:
    raw = _game("abcd1234")
    raw.update(changes)
    with pytest.raises(GameSkipped) as exc:
        parse_lichess_game(raw, USER)
    assert exc.value.reason == reason


def test_standard_initial_fen_is_not_a_setup() -> None:
    raw = _game("abcd1234")
    raw["initialFen"] = chess.STARTING_FEN
    assert parse_lichess_game(raw, USER)["ply_count"] == 4


@pytest.mark.parametrize(("variant_header", "extra", "reason"), [
    ("Chess960", '[SetUp "1"]\n[FEN "bqnbrkrn/pppppppp/8/8/8/8/PPPPPPPP/BQNBRKRN w KQkq - 0 1"]\n',
     pgn_parser.SKIP_VARIANT),
    ("Bughouse", "", pgn_parser.SKIP_VARIANT),  # python-chess raises on it
    ("Crazyhouse", "", pgn_parser.SKIP_VARIANT),
    ("From Position", '[SetUp "1"]\n[FEN "rnbqkbnr/pppppppp/8/8/8/5N2/PPPPPPPP/RNBQKB1R b KQkq - 1 1"]\n',
     pgn_parser.SKIP_SETUP),
    ("Standard", '[SetUp "1"]\n[FEN "4k3/8/8/8/8/8/4P3/4K3 w - - 0 1"]\n', pgn_parser.SKIP_SETUP),
])
def test_pgn_headers_decide_variant_and_setup(variant_header: str, extra: str, reason: str) -> None:
    pgn = (
        f'[White "{USER}"]\n[Black "{OPP}"]\n[Result "*"]\n[Variant "{variant_header}"]\n'
        f'{extra}\n1. e4 *\n'
    )
    with pytest.raises(GameSkipped) as exc:
        pgn_parser.parse_game_pgn(pgn, USER, time_control="180")
    assert exc.value.reason == reason


def test_chesscom_variants_and_setups_are_skipped() -> None:
    base = {"url": "https://www.chess.com/game/live/1", "time_class": "blitz", "end_time": 1_700_000_000}
    pgn = f'[White "{USER}"]\n[Black "{OPP}"]\n[Result "1-0"]\n[TimeControl "180"]\n\n1. e4 e5 1-0\n'
    assert pgn_parser.parse_chesscom_game({**base, "pgn": pgn, "rules": "chess"}, USER)["ply_count"] == 2
    for rules in ("chess960", "bughouse", "crazyhouse", "kingofthehill", "threecheck", "oddschess"):
        with pytest.raises(GameSkipped) as exc:
            pgn_parser.parse_chesscom_game({**base, "pgn": pgn, "rules": rules}, USER)
        assert (exc.value.reason, exc.value.detail) == (pgn_parser.SKIP_VARIANT, rules)
    setup = pgn.replace('[TimeControl "180"]', '[TimeControl "180"]\n[SetUp "1"]\n'
                        '[FEN "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"]')
    # A FEN header with the normal starting position is fine.
    assert pgn_parser.parse_chesscom_game({**base, "pgn": setup}, USER)["ply_count"] == 2
    odd = setup.replace("RNBQKBNR w", "RNBQKBN1 w")
    with pytest.raises(GameSkipped) as exc:
        pgn_parser.parse_chesscom_game({**base, "pgn": odd}, USER)
    assert exc.value.reason == pgn_parser.SKIP_SETUP


def test_game_urls() -> None:
    assert game_url("chesscom", "123", "blitz", "white") == "https://www.chess.com/game/live/123"
    assert game_url("chesscom", "123", "daily", "black") == "https://www.chess.com/game/daily/123"
    assert game_url("chesscom", "not-an-id", "blitz", "white") is None
    assert game_url("lichess", "abcd1234", "blitz", "white") == "https://lichess.org/abcd1234"
    assert game_url("lichess", "abcd1234", "rapid", "black") == "https://lichess.org/abcd1234/black"
    assert game_url("lichess", "../x", "rapid", "black") is None


# --- the client against a fake Lichess -----------------------------------------------------

class FakeLichess:
    """Answers the user and export endpoints from a list of games, the way
    the reference describes them: newest first, ``since``/``until`` on the
    creation time (inclusive), ``max``, ``perfType``."""

    def __init__(self, router: respx.MockRouter, games: list[dict[str, Any]], *,
                 username: str = USER, created: datetime | None = None,
                 count: dict[str, int] | None = None) -> None:
        self.games = games
        self.requests: list[dict[str, str]] = []
        user: dict[str, Any] = {
            "id": username.lower(), "username": username,
            "createdAt": _ms(created or NOW - timedelta(days=70)),
        }
        if count is not None:
            user["count"] = count
        self.user_route = router.get(f"{BASE_URL}/api/user/{username}").mock(
            return_value=httpx.Response(200, json=user),
        )
        self.games_route = router.route(
            method="GET", host="lichess.org", path=f"/api/games/user/{username}",
        ).mock(side_effect=self.answer)

    def answer(self, request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        self.requests.append(params)
        assert request.headers["accept"] == "application/x-ndjson"
        assert params["clocks"] == "true" and params["pgnInJson"] == "true"
        assert params["evals"] == "false"
        since, until = int(params["since"]), int(params["until"])
        perf = params.get("perfType")
        chosen = sorted(
            (g for g in self.games
             if since <= g["createdAt"] <= until and (perf is None or g["speed"] == perf)),
            key=lambda g: g["createdAt"], reverse=True,
        )[: int(params["max"])]
        body = "".join(json.dumps(g) + "\n" for g in chosen)
        return httpx.Response(200, content=body.encode(), headers={"content-type": "application/x-ndjson"})


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch: pytest.MonkeyPatch, lichess_waits: list[float]) -> list[float]:
    """Retries, the 429 pause and the gaps between requests are recorded
    instead of waited for (conftest's ``lichess_waits``); retries come
    without a delay of their own."""
    monkeypatch.setattr(LichessClient, "retry_delays", (0.0, 0.0, 0.0))
    monkeypatch.setattr(LichessClient, "check_retry_delays", (0.0,))
    monkeypatch.setattr(ChessComClient, "retry_delays", (0.0, 0.0, 0.0))
    return lichess_waits


@pytest.fixture
def router() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False, assert_all_mocked=True) as r:
        yield r


async def _collect(client: LichessClient, since: datetime | None = None) -> list[tuple[str, list[str] | None]]:
    out = []
    async for batch in client.iter_batches(USER, since):
        out.append((batch.label, None if batch.games is None else [g["id"] for g in batch.games]))
    return out


async def test_whole_history_is_one_range_read_in_chunks(
    router: respx.MockRouter,
) -> None:
    """A full import of an account with games over several months: one
    range from the creation date, newest first, ``chunk_size`` games per
    request; each request continues at the oldest game of the one before."""
    created = NOW - timedelta(days=130)
    games = [_game(f"rng{i:05d}", created=NOW - timedelta(hours=11 * i + 1)) for i in range(250)]
    fake = FakeLichess(router, games, created=created)
    client = LichessClient()
    try:
        batches = await _collect(client)
    finally:
        await client.close()
    assert LichessClient.chunk_size == 200
    # Two requests for 250 games: 200, then the rest (the boundary game
    # comes back, ``until`` being inclusive, and is dropped).
    assert len(fake.requests) == 2
    first, second = fake.requests
    assert first["max"] == "200" and first["sort"] == "dateDesc"
    assert first["since"] == second["since"] == str(_ms(created))
    oldest_of_first = min(g["createdAt"] for g in games[:200])
    assert int(second["until"]) == oldest_of_first
    ids = [i for _, batch in batches for i in (batch or [])]
    assert len(ids) == len(set(ids)) == 250
    assert ids[0] == "rng00000"  # newest first
    assert all(label == "games" for label, _ in batches)


async def test_a_429_is_logged_with_what_lichess_said(
    router: respx.MockRouter, no_waiting: list[float], caplog: pytest.LogCaptureFixture,
) -> None:
    router.get(f"{BASE_URL}/api/user/{USER}").mock(side_effect=[
        httpx.Response(
            429, text="Too many requests. Try again later.",
            headers={"Retry-After": "90", "X-RateLimit-Remaining": "0"},
        ),
        httpx.Response(200, json={"id": "testplayer", "username": USER}),
    ])
    client = LichessClient()
    caplog.set_level(logging.WARNING, logger="chess_review.ingestion.lichess")
    try:
        await client.get_user(USER)
    finally:
        await client.close()
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "Too many requests. Try again later." in logged
    assert "Retry-After: 90" in logged and "x-ratelimit-remaining: 0" in logged.lower()
    # The pause runs from the 429: Retry-After (longer than a minute) plus
    # the margin; the retry then went through.
    assert max(no_waiting) >= 90 + lichess.RATE_LIMIT_MARGIN_S
    assert lichess.current_gap() == 2 * lichess.MIN_GAP_S


async def test_requests_are_spaced_and_a_429_widens_the_gap(
    router: respx.MockRouter, no_waiting: list[float],
) -> None:
    ok = httpx.Response(200, json={"id": "testplayer", "username": USER})
    router.get(f"{BASE_URL}/api/user/{USER}").mock(side_effect=[ok, ok, httpx.Response(429), ok, ok])
    client = LichessClient()
    try:
        await client.get_user(USER)   # the first request: no wait
        await client.get_user(USER)   # one gap after the first response
        await client.get_user(USER)   # a gap, a 429, the pause, then the retry
        await client.get_user(USER)   # the wider gap
    finally:
        await client.close()
    pause = lichess.RATE_LIMIT_WAIT_S + lichess.RATE_LIMIT_MARGIN_S
    assert no_waiting == [lichess.MIN_GAP_S, lichess.MIN_GAP_S, pause, 2 * lichess.MIN_GAP_S]


async def test_the_check_gives_up_after_a_second_429(router: respx.MockRouter) -> None:
    route = router.get(f"{BASE_URL}/api/user/{USER}").mock(return_value=httpx.Response(429))
    client = LichessClient()
    try:
        with pytest.raises(LichessRateLimitedError) as exc:
            await client.check_player(USER)
    finally:
        await client.close()
    assert str(exc.value) == LIMITED_CHECK_MESSAGE
    assert route.call_count == 2


async def test_a_request_that_keeps_failing_ends_the_range(router: respx.MockRouter) -> None:
    created = NOW - timedelta(days=40)
    router.get(f"{BASE_URL}/api/user/{USER}").mock(return_value=httpx.Response(
        200, json={"id": "testplayer", "username": USER, "createdAt": _ms(created)},
    ))
    route = router.route(method="GET", host="lichess.org", path=f"/api/games/user/{USER}").mock(
        return_value=httpx.Response(503),
    )
    client = LichessClient()
    try:
        batches = []
        async for batch in client.iter_batches(USER):
            batches.append(batch)
    finally:
        await client.close()
    # Four attempts, then the range ends where it stopped (here: at once).
    assert route.call_count == 4
    assert len(batches) == 1 and batches[0].games is None
    assert batches[0].stopped_at is not None
    # ``until`` of the first request: the moment the import started.
    assert abs((batches[0].stopped_at - datetime.now(timezone.utc)).total_seconds()) < 60


async def test_unknown_or_closed_user(router: respx.MockRouter) -> None:
    router.get(f"{BASE_URL}/api/user/{USER}").mock(return_value=httpx.Response(404))
    client = LichessClient()
    try:
        with pytest.raises(LichessPlayerNotFoundError) as exc:
            await client.check_player(USER)
        assert f"Lichess user '{USER}' was not found" in str(exc.value)
        router.get(f"{BASE_URL}/api/user/{OTHER}").mock(return_value=httpx.Response(
            200, json={"id": OTHER.lower(), "username": OTHER, "disabled": True},
        ))
        with pytest.raises(LichessPlayerNotFoundError) as exc:
            await client.check_player(OTHER)
        assert "closed" in str(exc.value)
    finally:
        await client.close()


# --- the importer with Lichess ----------------------------------------------------------

async def _lichess_player(session: AsyncSession, username: str = USER) -> Player:
    return await make_player(session, username, provider="lichess")


async def _run_import(
    player: Player, *, full: bool = False, progress: JobState | None = None,
    job_id: uuid.UUID | None = None,
) -> tuple[tasks._Stats, list[str]]:
    """``tasks._import_games`` for the player: every account through its
    own source client (respx answers them)."""
    async with async_session() as s:
        job = ImportJob(player_id=player.id, status="running")
        if job_id is not None:
            job.id = job_id
        s.add(job)
        await s.commit()
        jid = job.id
    stats = tasks._Stats()
    queue: asyncio.Queue[str] = asyncio.Queue()
    await tasks._import_games(
        player.id, jid, stats, progress or JobState(), queue, full=full,
    )
    items = []
    while not queue.empty():
        items.append(queue.get_nowait())
    return stats, items


async def _games_of(pid: uuid.UUID) -> list[Game]:
    async with async_session() as s:
        return list((await s.execute(
            select(Game).where(Game.player_id == pid).order_by(Game.played_at)
        )).scalars().all())


async def test_import_stores_lichess_games_and_counts_skips(
    session: AsyncSession, router: respx.MockRouter,
) -> None:
    player = await _lichess_player(session)
    await session.commit()
    day = NOW - timedelta(days=1)
    games = [
        _game("good0001", created=day - timedelta(minutes=1), speed="classical", clock=(1800, 20)),
        _game("good0002", created=day - timedelta(minutes=2), speed="correspondence", clock=None, days=1),
        _game("c960game", created=day - timedelta(minutes=3), variant="chess960"),
        _game("zhgame01", created=day - timedelta(minutes=4), variant="crazyhouse"),
        _game("posgame1", created=day - timedelta(minutes=5), variant="fromPosition"),
        _game("abort001", created=day - timedelta(minutes=6), status="aborted", winner=None),
        _game("nostart1", created=day - timedelta(minutes=7), status="noStart", winner=None),
        _game("broken01", created=day - timedelta(minutes=8),
              pgn='[White "TestPlayer"]\n[Black "x"]\n\n1. e4 e5 2. Ke3 *\n'),
    ]
    FakeLichess(router, games, created=NOW - timedelta(days=3))

    stats, queued = await _run_import(player)

    stored = await _games_of(player.id)
    assert sorted(g.provider_game_id for g in stored) == ["good0001", "good0002"]
    assert all(g.provider == "lichess" for g in stored)
    assert {g.time_class for g in stored} == {"classical", "daily"}
    assert stats.skipped_games == {
        pgn_parser.SKIP_VARIANT: 2, pgn_parser.SKIP_SETUP: 1,
        pgn_parser.SKIP_ABORTED: 2, pgn_parser.SKIP_UNREADABLE: 1,
    }
    assert (stats.new_games, stats.total_games, stats.imported) == (2, 2, 2)
    assert queued[-1] == tasks._SENTINEL and len(queued) == 3
    note = " ".join(tasks._job_notes(stats))
    assert "Skipped 6 game(s)" in note
    assert "2 in another chess variant (chess960, crazyhouse)" in note
    assert "1 from a set-up starting position" in note and "2 aborted or never started" in note
    assert "1 that could not be read" in note
    async with async_session() as s:
        stored_player = await s.get(Player, player.id)
        assert stored_player is not None and stored_player.last_imported_at is not None
        assert stored_player.total_games_imported == 2


async def test_incremental_import_resumes_from_the_last_import(
    session: AsyncSession, router: respx.MockRouter,
) -> None:
    player = await _lichess_player(session)
    last = NOW - timedelta(days=3)
    await set_watermark(session, player, last)
    await session.commit()
    games = [
        _game("newgame1", created=NOW - timedelta(days=1)),
        _game("oldgame1", created=NOW - timedelta(days=10)),  # before the import window
        # Started long before the last import, finished after it.
        _game("corresp1", created=NOW - timedelta(days=100), speed="correspondence",
              clock=None, days=3),
    ]
    games[2]["lastMoveAt"] = _ms(NOW - timedelta(days=1))
    fake = FakeLichess(router, games, created=NOW - timedelta(days=400))

    await _run_import(player)

    assert sorted(g.provider_game_id for g in await _games_of(player.id)) == ["corresp1", "newgame1"]
    window_start = _ms(last - timedelta(days=1))
    main = [r for r in fake.requests if "perfType" not in r]
    assert min(int(r["since"]) for r in main) == window_start
    lookback = [r for r in fake.requests if r.get("perfType") == "correspondence"]
    assert len(lookback) == 1 and int(lookback[0]["until"]) == window_start


async def test_cancel_in_the_middle_of_a_stream(
    session: AsyncSession, router: respx.MockRouter, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(LichessClient, "chunk_size", 2)
    player = await _lichess_player(session)
    await session.commit()
    t0 = NOW - timedelta(hours=5)
    first_chunk = [_game("first001", created=t0), _game("first002", created=t0 - timedelta(minutes=1))]
    blocked = asyncio.Event()
    never = asyncio.Event()
    router.get(f"{BASE_URL}/api/user/{USER}").mock(return_value=httpx.Response(
        200, json={"id": "testplayer", "username": USER, "createdAt": _ms(NOW - timedelta(hours=6))},
    ))

    async def stalled_stream() -> AsyncIterator[bytes]:
        yield (json.dumps(_game("second01", created=t0 - timedelta(minutes=2))) + "\n").encode()
        blocked.set()
        await never.wait()  # Lichess stops sending in the middle of the stream
        yield b""

    answers = iter([
        httpx.Response(200, content="".join(json.dumps(g) + "\n" for g in first_chunk).encode()),
        httpx.Response(200, content=stalled_stream()),
    ])
    router.route(method="GET", host="lichess.org", path=f"/api/games/user/{USER}").mock(
        side_effect=lambda request: next(answers),
    )

    task = asyncio.create_task(_run_import(player))
    await asyncio.wait_for(blocked.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    # The first chunk is stored, the stalled one is not, and the watermark
    # did not move (the next import reads the period again).
    assert sorted(g.provider_game_id for g in await _games_of(player.id)) == ["first001", "first002"]
    async with async_session() as s:
        stored = await s.get(Player, player.id)
        assert stored is not None and stored.last_imported_at is None


async def test_unknown_lichess_user_fails_the_job_readably(
    session: AsyncSession, router: respx.MockRouter,
) -> None:
    player = await _lichess_player(session)
    job = ImportJob(player_id=player.id, status="pending")
    session.add(job)
    await session.commit()
    router.get(f"{BASE_URL}/api/user/{USER}").mock(return_value=httpx.Response(404))

    class _Pool:
        available = False

    with pytest.raises(LichessPlayerNotFoundError):
        await tasks.import_and_analyze(str(player.id), job_id=str(job.id), sf_pool=_Pool(), progress=JobState())
    async with async_session() as s:
        stored = await s.get(ImportJob, job.id)
        assert stored is not None and stored.status == "failed"
        assert stored.error is not None and f"Lichess user '{USER}' was not found" in stored.error


async def test_import_and_analyze_picks_the_source_from_the_account(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    player = await _lichess_player(session)
    job = ImportJob(player_id=player.id, status="pending")
    session.add(job)
    await session.commit()
    seen: list[tuple[str, str]] = []

    async def fake_account(session, pid, jid, account, client, stats, progress, game_queue, **kw):  # type: ignore[no-untyped-def]
        seen.append((type(client).__name__, account.username))

    class _Pool:
        available = False

    monkeypatch.setattr(tasks, "_import_account", fake_account)
    await tasks.import_and_analyze(str(player.id), job_id=str(job.id), sf_pool=_Pool(), progress=JobState())
    assert seen == [("LichessClient", USER)]


# --- one range: stops, the watermark, lasting limits, empty accounts ------------------------

NAME = "alice"


class _EmptyPool:
    """An engine pool that is available but never asked: these imports
    store no game, so the analysis has nothing to do."""

    available = True
    pool_size = 1


async def _account(pid: uuid.UUID, provider: str) -> PlayerAccount:
    async with async_session() as s:
        return (await s.execute(
            select(PlayerAccount).where(
                PlayerAccount.player_id == pid, PlayerAccount.provider == provider,
            )
        )).scalar_one()


async def _job_row(jid: uuid.UUID) -> ImportJob:
    async with async_session() as s:
        job = await s.get(ImportJob, jid)
        assert job is not None
        return job


async def _new_job(session: AsyncSession, player: Player) -> ImportJob:
    job = ImportJob(player_id=player.id, status="pending")
    session.add(job)
    await session.commit()
    return job


def _failing_after(fake: FakeLichess, ok_requests: int) -> list[int]:
    """Let the fake export answer ``ok_requests`` requests, then fail every
    attempt with a 503 (the games stay where they are for a later import).
    Returns the list of statuses sent."""
    sent: list[int] = []
    answer = fake.answer

    def flaky(request: httpx.Request) -> httpx.Response:
        if len([s for s in sent if s == 200]) >= ok_requests:
            sent.append(503)
            return httpx.Response(503)
        sent.append(200)
        return answer(request)

    fake.games_route.mock(side_effect=flaky)
    return sent


async def test_empty_account_costs_one_lookup_and_ends_with_a_clear_note(
    session: AsyncSession, router: respx.MockRouter,
) -> None:
    player = await _lichess_player(session, NAME)
    job = await _new_job(session, player)
    fake = FakeLichess(router, [], username=NAME, created=NOW - timedelta(days=2000),
                       count={"all": 0, "import": 0})
    progress = JobState()
    await asyncio.wait_for(tasks.import_and_analyze(
        str(player.id), job_id=str(job.id), sf_pool=_EmptyPool(), progress=progress,
    ), 10)
    assert fake.user_route.call_count == 1
    assert fake.requests == []  # count.all is 0: no export request at all
    stored = await _job_row(job.id)
    assert stored.status == "done"
    assert stored.error == f"Lichess has no games played by {NAME}."
    assert progress.note_is_info  # informs; no problem with the import
    assert (await _account(player.id, "lichess")).last_imported_at is not None


async def test_empty_account_without_counts_costs_one_export_request(
    session: AsyncSession, router: respx.MockRouter,
) -> None:
    player = await _lichess_player(session, NAME)
    await session.commit()
    fake = FakeLichess(router, [], username=NAME, created=NOW - timedelta(days=2000))
    stats, _ = await _run_import(player)
    assert fake.user_route.call_count == 1 and len(fake.requests) == 1
    assert stats.info_notes == [f"Lichess has no games played by {NAME}."]
    assert tasks._job_notes(stats) == []


async def test_the_owners_case_replayed(
    session: AsyncSession, router: respx.MockRouter, no_waiting: list[float],
) -> None:
    """An account created about six years ago with one game played there,
    from a set-up position, and 76 games uploaded for analysis: a lookup
    and one export request, no long waits, and a note that says so."""
    player = await _lichess_player(session, NAME)
    job = await _new_job(session, player)
    created = NOW - timedelta(days=71 * 30)
    setup = _game("setup001", created=NOW - timedelta(days=900), variant="fromPosition",
                  white=NAME)
    fake = FakeLichess(router, [setup], username=NAME, created=created,
                       count={"all": 1, "import": 76})
    progress = JobState()
    await asyncio.wait_for(tasks.import_and_analyze(
        str(player.id), job_id=str(job.id), sf_pool=_EmptyPool(), progress=progress,
    ), 10)
    assert fake.user_route.call_count == 1 and len(fake.requests) == 1
    assert fake.requests[0]["since"] == str(_ms(created))
    assert all(w <= lichess.MIN_GAP_S for w in no_waiting), no_waiting
    stored = await _job_row(job.id)
    assert stored.status == "done"
    assert stored.error == (
        f"Lichess has 1 game played by {NAME}, and it started from a set-up position, "
        "which the analysis can't use. The 76 games uploaded to Lichess for analysis are "
        "not games played there and are not imported."
    )
    assert progress.note_is_info


async def test_empty_account_note_names_every_reason_and_only_on_a_first_import(
    session: AsyncSession, router: respx.MockRouter,
) -> None:
    player = await _lichess_player(session, NAME)
    await session.commit()
    games = [
        _game("c960aaaa", created=NOW - timedelta(days=3), variant="chess960", white=NAME),
        _game("setupbbb", created=NOW - timedelta(days=4), variant="fromPosition", white=NAME),
        _game("setupccc", created=NOW - timedelta(days=5), variant="fromPosition", white=NAME),
    ]
    FakeLichess(router, games, username=NAME, created=NOW - timedelta(days=10),
                count={"all": 3, "import": 1})
    stats, _ = await _run_import(player)
    assert stats.info_notes == [
        f"Lichess has 3 games played by {NAME}, and the analysis can't use any of them: "
        "1 in another chess variant (chess960); 2 from a set-up starting position. "
        "The 1 game uploaded to Lichess for analysis is not a game played there and is "
        "not imported."
    ]
    # Not said twice: the general note about skipped games leaves them out.
    assert tasks._job_notes(stats) == []
    # The next (incremental) import says nothing: the card stays quiet.
    again, _ = await _run_import(player)
    assert again.info_notes == [] and tasks._job_notes(again) == []


async def test_a_download_that_stops_keeps_the_watermark_full_import(
    session: AsyncSession, router: respx.MockRouter,
) -> None:
    player = await _lichess_player(session, NAME)
    await session.commit()
    games = [_game(f"stp{i:05d}", created=NOW - timedelta(hours=7 * i + 1), white=NAME)
             for i in range(250)]
    fake = FakeLichess(router, games, username=NAME, created=NOW - timedelta(days=120))
    _failing_after(fake, ok_requests=1)

    stats, _ = await _run_import(player)

    assert len(await _games_of(player.id)) == 200
    oldest = datetime.fromtimestamp(min(g["createdAt"] for g in games[:200]) / 1000, tz=timezone.utc)
    assert tasks._job_notes(stats) == [
        f"The Lichess download stopped at {oldest:%m-%Y}; the rest is fetched at the next import."
    ]
    assert stats.info_notes == []
    # A first import stays a first import: the next one reads the whole range.
    assert (await _account(player.id, "lichess")).last_imported_at is None

    fake.games_route.mock(side_effect=fake.answer)
    fake.requests.clear()
    stats, _ = await _run_import(player)
    assert tasks._job_notes(stats) == []
    stored = await _games_of(player.id)
    assert len(stored) == len({g.provider_game_id for g in stored}) == 250
    assert fake.requests[0]["since"] == str(_ms(NOW - timedelta(days=120)))
    assert (await _account(player.id, "lichess")).last_imported_at is not None


async def test_a_download_that_stops_keeps_the_watermark_incremental_import(
    session: AsyncSession, router: respx.MockRouter, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(LichessClient, "chunk_size", 2)
    player = await _lichess_player(session, NAME)
    mark = NOW - timedelta(days=5)
    await set_watermark(session, player, mark)
    await session.commit()
    games = [_game(f"inc{i:05d}", created=NOW - timedelta(hours=10 * i + 1), white=NAME)
             for i in range(5)]
    fake = FakeLichess(router, games, username=NAME, created=NOW - timedelta(days=300))
    _failing_after(fake, ok_requests=1)

    stats, _ = await _run_import(player)
    window = str(_ms(mark - timedelta(days=1)))
    assert {r["since"] for r in fake.requests} == {window}
    assert "download stopped at" in " ".join(tasks._job_notes(stats))
    # Unchanged, so the next import starts from the same moment again.
    held = (await _account(player.id, "lichess")).last_imported_at
    assert held is not None and tasks._as_utc(held) == mark

    fake.games_route.mock(side_effect=fake.answer)
    fake.requests.clear()
    await _run_import(player)
    assert fake.requests[0]["since"] == window
    assert sorted(g.provider_game_id for g in await _games_of(player.id)) == sorted(
        g["id"] for g in games
    )


async def test_a_lichess_stop_holds_only_its_own_watermark(
    session: AsyncSession, router: respx.MockRouter,
) -> None:
    from test_import_flow import _raw

    player = await make_player(session, "ccname")
    await make_account(session, player, "lichess", NAME)
    await session.commit()
    month = f"{CHESSCOM_URL}/player/ccname/games/2026/05"
    router.get(f"{CHESSCOM_URL}/player/ccname/games/archives").mock(
        return_value=httpx.Response(200, json={"archives": [month]}),
    )
    raw = _raw("8001", ["e4", "e5"], datetime(2026, 5, 3, tzinfo=timezone.utc))
    raw["pgn"] = raw["pgn"].replace("testplayer", "ccname")
    router.get(month).mock(return_value=httpx.Response(200, json={"games": [raw]}))
    fake = FakeLichess(router, [_game("li000001", white=NAME)], username=NAME,
                       created=NOW - timedelta(days=30))
    _failing_after(fake, ok_requests=0)

    stats, _ = await _run_import(player)

    assert [(g.provider, g.provider_game_id) for g in await _games_of(player.id)] == [
        ("chesscom", "8001"),
    ]
    assert (await _account(player.id, "chesscom")).last_imported_at is not None
    assert (await _account(player.id, "lichess")).last_imported_at is None
    assert "The Lichess download stopped at" in " ".join(tasks._job_notes(stats))


async def test_a_lasting_rate_limit_stops_the_account_not_the_job(
    session: AsyncSession, router: respx.MockRouter, no_waiting: list[float],
) -> None:
    from test_import_flow import _raw
    from test_lichess_cloud_gate import _FakeEnginePool

    player = await make_player(session, "ccname")
    await make_account(session, player, "lichess", NAME)
    job = await _new_job(session, player)
    month = f"{CHESSCOM_URL}/player/ccname/games/2026/05"
    router.get(f"{CHESSCOM_URL}/player/ccname/games/archives").mock(
        return_value=httpx.Response(200, json={"archives": [month]}),
    )
    raw = _raw("8001", ["e4", "e5"], datetime(2026, 5, 3, tzinfo=timezone.utc))
    raw["pgn"] = raw["pgn"].replace("testplayer", "ccname")
    router.get(month).mock(return_value=httpx.Response(200, json={"games": [raw]}))
    fake = FakeLichess(router, [_game("li000001", white=NAME)], username=NAME,
                       created=NOW - timedelta(days=30))
    fake.games_route.mock(return_value=httpx.Response(429))

    progress = JobState()
    await asyncio.wait_for(tasks.import_and_analyze(
        str(player.id), job_id=str(job.id), sf_pool=_FakeEnginePool(), progress=progress,
    ), 10)

    # Two export requests (the second after the pause), then it stops.
    assert fake.games_route.call_count == LichessClient.rate_limit_attempts == 2
    pause = lichess.RATE_LIMIT_WAIT_S + lichess.RATE_LIMIT_MARGIN_S
    assert [w for w in no_waiting if w > lichess.MAX_GAP_S] == [pause]
    stored = await _job_row(job.id)
    assert stored.status == "done" and not progress.note_is_info
    assert stored.error == f"The import from Lichess ({NAME}) stopped: {LIMITED_MESSAGE}"
    assert [g.provider_game_id for g in await _games_of(player.id)] == ["8001"]
    assert (await _account(player.id, "lichess")).last_imported_at is None
    assert (await _account(player.id, "chesscom")).last_imported_at is not None
    assert progress.waiting_until is None and progress.waiting_source is None


async def test_a_lasting_rate_limit_on_the_only_account_fails_the_job(
    session: AsyncSession, router: respx.MockRouter,
) -> None:
    player = await _lichess_player(session, NAME)
    job = await _new_job(session, player)
    router.get(f"{BASE_URL}/api/user/{NAME}").mock(return_value=httpx.Response(429))

    class _NoAnalysis:
        available = False

    with pytest.raises(LichessRateLimitedError):
        await tasks.import_and_analyze(
            str(player.id), job_id=str(job.id), sf_pool=_NoAnalysis(), progress=JobState(),
        )
    stored = await _job_row(job.id)
    assert stored.status == "failed" and stored.error is not None
    assert LIMITED_MESSAGE in stored.error


# --- deduplication per player ----------------------------------------------------------

async def test_a_game_between_two_followed_players_belongs_to_both(
    session: AsyncSession, router: respx.MockRouter,
) -> None:
    first = await _lichess_player(session, USER)
    second = await _lichess_player(session, OTHER)
    await session.commit()
    shared = _game("shared01", created=NOW - timedelta(days=1), white=USER, black=OTHER, winner="black")
    FakeLichess(router, [shared], username=USER, created=NOW - timedelta(days=5))
    FakeLichess(router, [shared], username=OTHER, created=NOW - timedelta(days=5))

    await _run_import(first)
    await _run_import(second)
    stats, _ = await _run_import(first, full=True)  # again: nothing new

    a, b = await _games_of(first.id), await _games_of(second.id)
    assert [(g.provider_game_id, g.user_color, g.user_result) for g in a] == [("shared01", "white", "loss")]
    assert [(g.provider_game_id, g.user_color, g.user_result) for g in b] == [("shared01", "black", "win")]
    assert stats.new_games == 0


async def test_chesscom_game_of_two_followed_players_belongs_to_both(
    session: AsyncSession, router: respx.MockRouter,
) -> None:
    from test_import_flow import _raw

    first = await make_player(session, "testplayer")
    second = await make_player(session, "opponent")
    await session.commit()
    month = f"{CHESSCOM_URL}/player/{{}}/games/2026/05"
    raw = _raw("5001", ["e4", "e5"], datetime(2026, 5, 3, tzinfo=timezone.utc))
    for name in ("testplayer", "opponent"):
        router.get(f"{CHESSCOM_URL}/player/{name}/games/archives").mock(
            return_value=httpx.Response(200, json={"archives": [month.format(name)]}),
        )
        router.get(month.format(name)).mock(return_value=httpx.Response(200, json={"games": [raw]}))
    for player in (first, second):
        await _run_import(player)
    a, b = await _games_of(first.id), await _games_of(second.id)
    assert [(g.provider_game_id, g.user_color) for g in a] == [("5001", "white")]
    assert [(g.provider_game_id, g.user_color) for g in b] == [("5001", "black")]


async def test_chesscom_import_skips_variants_without_failing(
    session: AsyncSession, router: respx.MockRouter,
) -> None:
    from test_import_flow import _raw

    player = await make_player(session, "testplayer")
    await session.commit()
    end = datetime(2026, 5, 3, tzinfo=timezone.utc)
    good = _raw("5001", ["e4", "e5"], end)
    c960 = {**_raw("5002", ["e4"], end), "rules": "chess960"}
    bughouse = _raw("5003", ["e4"], end)
    bughouse["pgn"] = bughouse["pgn"].replace('[TimeControl "180"]', '[TimeControl "180"]\n[Variant "Bughouse"]')
    illegal = _raw("5004", ["e4"], end)
    illegal["pgn"] = illegal["pgn"].replace("1. e4", "1. e4 e5 2. Ke3")
    url = f"{CHESSCOM_URL}/player/testplayer/games/2026/05"
    router.get(f"{CHESSCOM_URL}/player/testplayer/games/archives").mock(
        return_value=httpx.Response(200, json={"archives": [url]}),
    )
    router.get(url).mock(return_value=httpx.Response(200, json={"games": [good, c960, bughouse, illegal]}))
    stats, _ = await _run_import(player)
    assert [g.provider_game_id for g in await _games_of(player.id)] == ["5001"]
    assert stats.skipped_games == {pgn_parser.SKIP_VARIANT: 2, pgn_parser.SKIP_UNREADABLE: 1}
    assert "Bughouse" in " ".join(tasks._job_notes(stats))


async def test_skips_in_the_reread_overlap_are_not_reported_again(
    session: AsyncSession, router: respx.MockRouter,
) -> None:
    player = await _lichess_player(session)
    await set_watermark(session, player, NOW - timedelta(hours=10))
    await session.commit()
    # Seen by the previous import (in the day of overlap), and a new one.
    seen_before = _game("c960old1", created=NOW - timedelta(hours=20), variant="chess960")
    new = _game("c960new1", created=NOW - timedelta(hours=2), variant="chess960")
    FakeLichess(router, [seen_before, new], created=NOW - timedelta(days=30))
    stats, _ = await _run_import(player)
    assert stats.skipped_games == {pgn_parser.SKIP_VARIANT: 2}
    assert stats.reported_skips == {pgn_parser.SKIP_VARIANT: 1}
    assert "Skipped 1 game(s)" in " ".join(tasks._job_notes(stats))


async def test_migration_15_makes_games_unique_per_player(session: AsyncSession) -> None:
    first = await make_player(session, "a")
    second = await make_player(session, "b")
    await session.commit()
    async with app_engine.begin() as conn:
        # A database from before: the global index.
        await conn.execute(text("DROP INDEX ux_games_player_provider_id"))
        await conn.execute(text(
            "CREATE UNIQUE INDEX ix_games_provider_id ON games (provider, provider_game_id)"
        ))
    async with app_engine.begin() as conn:
        summary = await migrations._step15_unique_games_per_player(conn)
    assert summary == "per-player unique index ensured, global index dropped"
    async with app_engine.connect() as conn:
        names = {r[0] for r in (await conn.execute(text(
            "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'games'"
        ))).all()}
    assert "ux_games_player_provider_id" in names and "ix_games_provider_id" not in names

    def game(pid: uuid.UUID) -> Game:
        return Game(
            player_id=pid, provider="lichess", provider_game_id="same0001", pgn="",
            white_username="a", black_username="b", user_color="white", result="1-0",
            user_result="win", time_control="180", time_class="blitz",
            played_at=NOW, ply_count=0,
        )

    async with async_session() as s:
        s.add_all([game(first.id), game(second.id)])
        await s.commit()
        assert (await s.execute(select(func.count()).select_from(Game))).scalar_one() == 2
    async with app_engine.begin() as conn:
        assert await migrations._step15_unique_games_per_player(conn) == "per-player unique index ensured"


# --- API ------------------------------------------------------------------------------

@pytest.fixture
async def http(app_db: None) -> AsyncIterator[httpx.AsyncClient]:
    app = FastAPI()
    app.include_router(players_api.router, prefix="/api")
    app.include_router(games_api.router, prefix="/api")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client


async def test_create_lichess_player_checks_lichess(
    http: httpx.AsyncClient, router: respx.MockRouter,
) -> None:
    route = router.get(f"{BASE_URL}/api/user/{USER}").mock(
        return_value=httpx.Response(200, json={"id": "testplayer", "username": USER}),
    )
    resp = await http.post("/api/players", json={"provider": "lichess", "username": USER})
    assert resp.status_code == 200, resp.text
    assert resp.json()["provider"] == "lichess" and route.call_count == 1
    # Same name on chess.com is another player (checked at chess.com).
    cc = router.get(f"{CHESSCOM_URL}/player/{USER}/games/archives").mock(
        return_value=httpx.Response(200, json={"archives": []}),
    )
    other = await http.post("/api/players", json={"provider": "chesscom", "username": USER})
    assert other.status_code == 200 and other.json()["id"] != resp.json()["id"]
    assert cc.call_count == 1


async def test_create_lichess_player_unknown_and_unreachable(
    http: httpx.AsyncClient, router: respx.MockRouter,
) -> None:
    router.get(f"{BASE_URL}/api/user/{USER}").mock(return_value=httpx.Response(404))
    resp = await http.post("/api/players", json={"provider": "lichess", "username": USER})
    assert resp.status_code == 422 and "Lichess user" in resp.json()["detail"]
    router.get(f"{BASE_URL}/api/user/{OTHER}").mock(side_effect=httpx.ConnectError("down"))
    resp = await http.post("/api/players", json={"provider": "lichess", "username": OTHER})
    assert resp.status_code == 502 and "Could not reach Lichess" in resp.json()["detail"]
    resp = await http.post(
        "/api/players", json={"provider": "lichess", "username": OTHER, "allow_unverified": True},
    )
    assert resp.status_code == 200 and resp.json()["provider"] == "lichess"
    bad = await http.post("/api/players", json={"provider": "lichess", "username": "two words"})
    assert bad.status_code == 422 and "Lichess username" in bad.json()["detail"][0]["msg"]


async def test_player_list_shows_source_counts_and_last_import(
    http: httpx.AsyncClient, session: AsyncSession,
) -> None:
    from conftest import make_game

    cc = await make_player(session, "ccplayer")
    li = await _lichess_player(session, "liplayer")
    li.last_imported_at = datetime(2026, 5, 1, tzinfo=timezone.utc)
    await make_game(session, li, ["e4"], analyzed=True)
    await make_game(session, li, ["d4"])
    await session.commit()
    resp = await http.get("/api/players")
    assert resp.status_code == 200
    rows = resp.json()
    assert [(r["username"], r["provider"], r["game_count"], r["analyzed_count"]) for r in rows] == [
        ("liplayer", "lichess", 2, 1), ("ccplayer", "chesscom", 0, 0),
    ]
    assert rows[0]["last_imported_at"].startswith("2026-05-01") and rows[1]["last_imported_at"] is None
    assert {r["id"] for r in rows} == {str(cc.id), str(li.id)}


async def test_game_endpoints_name_the_source_and_link_to_it(
    http: httpx.AsyncClient, session: AsyncSession, router: respx.MockRouter,
) -> None:
    player = await _lichess_player(session)
    await session.commit()
    FakeLichess(router, [_game("abcd1234", white=OPP, black=USER, winner="black")],
                created=NOW - timedelta(days=5))
    await _run_import(player)
    listing = (await http.get(f"/api/players/{player.id}/games")).json()["games"]
    assert [(g["provider"], g["source_url"]) for g in listing] == [
        ("lichess", "https://lichess.org/abcd1234/black"),
    ]
    detail = (await http.get(f"/api/games/{listing[0]['id']}")).json()
    assert detail["source_url"] == "https://lichess.org/abcd1234/black"
    assert detail["provider"] == "lichess"


class _TaskManagerStub:
    """What ``import_status`` asks of the app's ``TaskManager``."""

    def __init__(self) -> None:
        self.states: dict[str, JobState] = {}

    def state_for_key(self, job_key: str) -> JobState | None:
        return self.states.get(job_key)


def _status_app(tm: _TaskManagerStub) -> httpx.AsyncClient:
    app = FastAPI()
    app.include_router(players_api.router, prefix="/api")
    app.state.task_manager = tm
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def test_the_waiting_note_shows_during_a_pause_and_goes_after(
    session: AsyncSession, router: respx.MockRouter, monkeypatch: pytest.MonkeyPatch,
) -> None:
    player = await _lichess_player(session, NAME)
    await session.commit()
    fake = FakeLichess(router, [_game("wait0001", white=NAME, created=NOW - timedelta(days=1))],
                       username=NAME, created=NOW - timedelta(days=30))
    answer, sent = fake.answer, []

    def first_429(request: httpx.Request) -> httpx.Response:
        sent.append(1)
        return httpx.Response(429) if len(sent) == 1 else answer(request)

    fake.games_route.mock(side_effect=first_429)
    # The pause blocks until the test lets it go; gaps pass at once.
    paused, release = asyncio.Event(), asyncio.Event()
    now = [5_000.0]

    async def sleep(seconds: float) -> None:
        now[0] += seconds
        if seconds > lichess.MAX_GAP_S:
            paused.set()
            await release.wait()

    monkeypatch.setattr(lichess, "_sleep", sleep)
    monkeypatch.setattr(lichess, "_clock", lambda: now[0])
    tm = _TaskManagerStub()
    progress = JobState(status="running")
    jid = uuid.uuid4()
    tm.states[str(jid)] = progress
    url = f"/api/players/{player.id}/import/status"
    async with _status_app(tm) as http:
        task = asyncio.create_task(_run_import(player, progress=progress, job_id=jid))
        try:
            await asyncio.wait_for(paused.wait(), 5)
            during = (await http.get(url)).json()
        finally:
            release.set()
        await asyncio.wait_for(task, 5)
        after = (await http.get(url)).json()
    assert during["status"] == "running" and during["waiting_source"] == "Lichess"
    until = datetime.fromisoformat(during["waiting_until"])
    assert until.tzinfo is not None
    assert timedelta(seconds=55) < until - datetime.now(timezone.utc) < timedelta(seconds=70)
    assert after["waiting_until"] is None and after["waiting_source"] is None
    assert [g.provider_game_id for g in await _games_of(player.id)] == ["wait0001"]


async def test_the_wait_ends_with_the_next_answer(router: respx.MockRouter) -> None:
    router.get(f"{BASE_URL}/api/user/{USER}").mock(side_effect=[
        httpx.Response(429), httpx.Response(200, json={"id": "testplayer", "username": USER}),
    ])
    seen: list[datetime | None] = []
    client = LichessClient()
    client.on_wait = seen.append
    try:
        await client.get_user(USER)
    finally:
        await client.close()
    assert len(seen) == 2 and seen[0] is not None and seen[1] is None


async def test_status_says_whether_the_note_only_informs(
    session: AsyncSession,
) -> None:
    player = await _lichess_player(session, NAME)
    job = ImportJob(player_id=player.id, status="done",
                    error=f"Lichess has no games played by {NAME}.")
    session.add(job)
    await session.commit()
    tm = _TaskManagerStub()
    url = f"/api/players/{player.id}/import/status"
    async with _status_app(tm) as http:
        # Not known in memory (say, after a restart): shown as a warning.
        assert (await http.get(url)).json()["note_is_info"] is False
        tm.states[str(job.id)] = JobState(status="done", note_is_info=True)
        body = (await http.get(url)).json()
    assert body["note_is_info"] is True and body["waiting_until"] is None


async def test_a_finished_job_stays_findable_by_its_key() -> None:
    from chess_review.taskqueue.manager import TaskManager

    async def job(*, progress: JobState) -> None:
        progress.note_is_info = True

    tm = TaskManager()
    await tm.start()
    try:
        await tm.enqueue(job, job_key="k1")
        for _ in range(200):
            state = tm.state_for_key("k1")
            if state is not None and state.status == "done":
                break
            await asyncio.sleep(0.005)
        assert tm.find("k1") is None  # no longer cancellable
        state = tm.state_for_key("k1")
        assert state is not None and state.status == "done" and state.note_is_info
        assert tm.state_for_key("unknown") is None
    finally:
        await tm.stop()
