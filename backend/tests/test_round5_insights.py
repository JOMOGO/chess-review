"""Round 5 insights: how games end, thinking time per move, rating history,
punished opponent errors, opening extras, and the data they rest on
(termination and time spent, with their migration steps)."""

import typing
import uuid
from datetime import timedelta

import chess
import pytest
from sqlalchemy import insert, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from chess_review import migrations
from chess_review.analysis.game_classification import is_forced
from chess_review.analysis.winning import eval_outlook, is_clearly_lost
from chess_review.analytics import recommendations as rec
from chess_review.analytics.endings import drawn_from_won, get_game_endings
from chess_review.analytics.move_times import get_move_times, ratio_bucket
from chess_review.analytics.openings_winrate import get_opening_stats, recent_form
from chess_review.analytics.punishment import get_punishment, reply_outcome
from chess_review.analytics.rating_history import get_rating_history
from chess_review.api.games import Termination
from chess_review.db import optimize_database
from chess_review.ingestion import termination as term
from chess_review.ingestion.pgn_parser import parse_chesscom_game
from chess_review.models import Game, GameMove, Player, Position, PositionEval
from chess_review.util.fen import fen_key
from chess_review.util.time_control import move_times

from test_migrations import file_engine  # noqa: F401
from test_recommendation_detectors import T0, _player, mem_session  # noqa: F401

# --- termination ---------------------------------------------------------------------------

# Every Termination text seen in a real chess.com history (winner's name
# replaced by an invented one), plus the two draw texts chess.com documents
# that did not occur there.
_HEADER_CASES = [
    ("testplayer won by checkmate", term.CHECKMATE),
    ("Some-Opponent_99 won by resignation", term.RESIGNATION),
    ("testplayer won on time", term.TIMEOUT),
    ("opponent1 won - game abandoned", term.ABANDONED),
    ("Game drawn by stalemate", term.STALEMATE),
    ("Game drawn by agreement", term.AGREEMENT),
    ("Game drawn by repetition", term.REPETITION),
    ("Game drawn by insufficient material", term.INSUFFICIENT_MATERIAL),
    ("Game drawn by timeout vs insufficient material", term.TIMEOUT_VS_INSUFFICIENT),
    ("Game drawn by 50-move rule", term.FIFTY_MOVE),
    ("testplayer won by kingofthehill", term.UNKNOWN),
    ("", term.UNKNOWN),
    (None, term.UNKNOWN),
]


@pytest.mark.parametrize(("text_", "expected"), _HEADER_CASES)
def test_termination_from_header(text_: str | None, expected: str) -> None:
    assert term.termination_from_header(text_) == expected


@pytest.mark.parametrize(("white", "black", "expected"), [
    ("win", "checkmated", term.CHECKMATE),
    ("resigned", "win", term.RESIGNATION),
    ("win", "timeout", term.TIMEOUT),
    ("abandoned", "win", term.ABANDONED),
    ("stalemate", "stalemate", term.STALEMATE),
    ("agreed", "agreed", term.AGREEMENT),
    ("repetition", "repetition", term.REPETITION),
    ("insufficient", "insufficient", term.INSUFFICIENT_MATERIAL),
    ("50move", "50move", term.FIFTY_MOVE),
    ("timevsinsufficient", "timevsinsufficient", term.TIMEOUT_VS_INSUFFICIENT),
    ("win", "kingofthehill", term.UNKNOWN),
    (None, None, term.UNKNOWN),
])
def test_termination_from_chesscom_codes(white: str | None, black: str | None, expected: str) -> None:
    assert term.termination_from_chesscom(white, black) == expected


def test_termination_prefers_the_json_and_falls_back_to_the_header() -> None:
    raw = {"white": {"result": "win"}, "black": {"result": "resigned"}}
    assert term.game_termination(raw, "testplayer won on time") == term.RESIGNATION
    assert term.game_termination({}, "testplayer won on time") == term.TIMEOUT
    pgn = '[Event "Live Chess"]\n[Termination "Game drawn by repetition"]\n\n1. e4 e5 1/2-1/2'
    assert term.termination_from_pgn(pgn) == term.REPETITION
    assert term.termination_from_pgn('[Event "x"]\n\n1. e4 *') == term.UNKNOWN


def test_game_list_filter_accepts_every_stored_reason() -> None:
    assert set(typing.get_args(Termination)) == set(term.TERMINATIONS)


_PGN = """[Event "Live Chess"]
[White "testplayer"]
[Black "opponent"]
[Result "0-1"]
[TimeControl "180+2"]
[Termination "opponent won on time"]

1. e4 {[%clk 0:03:02]} 1... e5 {[%clk 0:03:01.5]} 2. Nf3 {[%clk 0:02:55]} 2... Nc6 {[%clk 0:02:50]} 0-1
"""


def test_parser_stores_termination_and_time_spent() -> None:
    raw = {
        "pgn": _PGN, "url": "https://www.chess.com/game/live/1", "time_class": "blitz",
        "end_time": 1_700_000_000,
        "white": {"result": "timeout"}, "black": {"result": "win"},
    }
    parsed = parse_chesscom_game(raw, "testplayer")
    assert parsed is not None
    assert parsed["termination"] == term.TIMEOUT
    # 180 s + 2 s increment: first moves from the start, then from the
    # side's own previous reading.
    assert [m["time_spent_ms"] for m in parsed["moves"]] == [0, 500, 9_000, 13_500]


# --- time spent ----------------------------------------------------------------------------

def test_move_times_with_increment_first_move_and_gaps() -> None:
    clocks = [602_000, 601_000, 590_000, None, 585_000, 595_000]
    assert move_times(clocks, "600+2") == [0, 1_000, 14_000, None, 7_000, None]


def test_move_times_without_clock_or_for_daily_games() -> None:
    assert move_times([100, 200], "1/86400") == [None, None]
    assert move_times([100, 200], "?") == [None, None]
    assert move_times([], "600") == []
    # A reading above what the previous one plus the increment allows.
    assert move_times([600_000, 600_000, 601_000], "600") == [0, 0, None]


# --- migration steps 10 and 11 ---------------------------------------------------------------

async def test_steps_10_and_11_fill_existing_games(file_engine: AsyncEngine) -> None:  # noqa: F811
    async with file_engine.begin() as conn:
        await conn.execute(text("ALTER TABLE games DROP COLUMN termination"))
        await conn.execute(text("ALTER TABLE game_moves DROP COLUMN time_spent_ms"))
        pid, pos = uuid.uuid4(), uuid.uuid4()
        await conn.execute(insert(Player).values(
            id=pid, provider="chesscom", username="testplayer", username_lower="testplayer",
        ))
        await conn.execute(insert(Position).values(id=pos, fen_key="k", material=0))
        games = {"live": ("600", _PGN), "daily": ("1/86400", '[Event "x"]\n\n1. e4 *')}
        for name, (tc, pgn) in games.items():
            gid = uuid.uuid5(uuid.NAMESPACE_DNS, name)
            await conn.execute(insert(Game.__table__).values(
                id=gid, player_id=pid, provider="chesscom", provider_game_id=name, pgn=pgn,
                white_username="w", black_username="b", user_color="white", result="0-1",
                user_result="loss", time_control=tc, time_class="rapid", played_at=T0,
                ply_count=2, created_at=T0,
            ))
            for ply, clock in ((1, 590_000), (2, 580_000)):
                await conn.execute(insert(GameMove.__table__).values(
                    id=uuid.uuid4(), game_id=gid, ply=ply, san="x", uci="a2a3",
                    position_before_id=pos, position_after_id=pos, clock_remaining_ms=clock,
                    is_user_move=ply == 1,
                ))
        s10 = await migrations._step10_store_game_termination(conn)
        s11 = await migrations._step11_store_move_time_spent(conn)
        terms = dict((await conn.execute(text(
            "SELECT provider_game_id, termination FROM games"))).all())
        spent = sorted((await conn.execute(text(
            "SELECT g.provider_game_id, m.ply, m.time_spent_ms FROM game_moves m "
            "JOIN games g ON g.id = m.game_id"))).all())
    assert s10 == "1 column added, termination stored for 2 game(s) (1 unknown)"
    assert s11 == "1 column added, time spent stored for 2 move(s) in 1 game(s)"
    assert terms == {"live": term.TIMEOUT, "daily": term.UNKNOWN}
    assert spent == [("daily", 1, None), ("daily", 2, None), ("live", 1, 10_000), ("live", 2, 20_000)]


async def test_steps_10_and_11_are_noops_on_a_fresh_database(file_engine: AsyncEngine) -> None:  # noqa: F811
    async with file_engine.begin() as conn:
        assert await migrations._step10_store_game_termination(conn) == (
            "0 columns added, termination stored for 0 game(s) (0 unknown)"
        )
        assert await migrations._step11_store_move_time_spent(conn) == (
            "0 columns added, time spent stored for 0 move(s) in 0 game(s)"
        )


def test_sqlite_version_parsing() -> None:
    from chess_review.db import _sqlite_version

    assert _sqlite_version("3.45.3") < (3, 46, 0) <= _sqlite_version("3.50.4")


async def test_optimize_writes_planner_statistics(file_engine: AsyncEngine) -> None:  # noqa: F811
    async with file_engine.begin() as conn:
        await conn.execute(insert(Player).values(
            id=uuid.uuid4(), provider="chesscom", username="testplayer", username_lower="testplayer",
        ))
    await optimize_database(file_engine)
    async with file_engine.connect() as conn:
        tables = (await conn.execute(text(
            "SELECT name FROM sqlite_master WHERE name = 'sqlite_stat1'"))).scalars().all()
    assert tables == ["sqlite_stat1"]


# --- shared helpers ------------------------------------------------------------------------

async def _ended_game(
    s: AsyncSession, pid: uuid.UUID, pos: uuid.UUID, *, result: str, termination: str,
    user_evals: list[int], time_class: str = "rapid", color: str = "white",
    hours: int = 0, analyzed: bool = True,
) -> Game:
    """A game whose positions after each ply have the given evals (user's
    point of view); the user is white unless ``color`` says otherwise."""
    sign = 1 if color == "white" else -1
    g = Game(
        player_id=pid, provider="chesscom", provider_game_id=str(uuid.uuid4()), pgn="",
        white_username="w", black_username="b", user_color=color,
        white_rating=1500, black_rating=1400, result="*", user_result=result,
        time_control="600", time_class=time_class, termination=termination,
        played_at=T0 + timedelta(hours=hours), ply_count=len(user_evals),
        analyzed_at=T0 if analyzed else None,
    )
    s.add(g)
    await s.flush()
    for i, cp in enumerate(user_evals):
        ply = i + 1
        s.add(GameMove(
            game_id=g.id, ply=ply, san="x", uci="a2a3", position_before_id=pos,
            position_after_id=pos, is_user_move=(ply % 2 == 1) == (color == "white"),
            eval_before_cp=0, eval_after_cp=sign * cp, cp_loss=0, classification="good",
            phase="middlegame",
        ))
    await s.flush()
    return g


# --- how games end -------------------------------------------------------------------------

def test_lost_and_won_definitions() -> None:
    assert is_clearly_lost(-200) and is_clearly_lost(-9990)
    assert not is_clearly_lost(-199)
    assert [eval_outlook(cp) for cp in (250, 0, -250)] == ["winning", "balanced", "lost"]
    # A won run that ends one ply before the stalemating move still counts.
    assert drawn_from_won([(1, 300), (2, 300), (3, 300), (4, 300), (5, 0)])
    assert not drawn_from_won([(1, 300), (2, 300), (3, 300), (4, 100), (5, 300)])


async def test_game_endings(mem_session: AsyncSession) -> None:  # noqa: F811
    s = mem_session
    pid, pos = await _player(s)
    # Lost on time: winning, level and lost at the flag; a daily one has no flag.
    await _ended_game(s, pid, pos, result="loss", termination="timeout", user_evals=[0, 0, 400], hours=1)
    await _ended_game(s, pid, pos, result="loss", termination="timeout", user_evals=[0, 0, 30], hours=2,
                      color="black")
    await _ended_game(s, pid, pos, result="loss", termination="timeout", user_evals=[0, 0, -900], hours=3)
    await _ended_game(s, pid, pos, result="loss", termination="timeout", user_evals=[0], hours=4,
                      time_class="daily")
    # Resigned at -1.5 (holdable) and at mate against (lost).
    await _ended_game(s, pid, pos, result="loss", termination="resignation", user_evals=[0, -150], hours=5)
    await _ended_game(s, pid, pos, result="loss", termination="resignation", user_evals=[0, -9980], hours=6)
    # Draws: stalemated the opponent from a won position; a repetition while
    # level; an unanalysed agreement.
    await _ended_game(s, pid, pos, result="draw", termination="stalemate",
                      user_evals=[300, 400, 500, 600, 0], hours=7)
    await _ended_game(s, pid, pos, result="draw", termination="repetition", user_evals=[0] * 6, hours=8)
    await _ended_game(s, pid, pos, result="draw", termination="agreement", user_evals=[0], hours=9,
                      analyzed=False)
    await _ended_game(s, pid, pos, result="win", termination="timeout", user_evals=[0], hours=10)
    await _ended_game(s, pid, pos, result="win", termination=None, user_evals=[0], hours=11)  # type: ignore[arg-type]

    out = await get_game_endings(s, pid)
    assert out["games"] == 11
    by = {o["result"]: o for o in out["outcomes"]}
    assert by["loss"]["reasons"] == [
        {"reason": "resignation", "count": 2}, {"reason": "timeout", "count": 4},
    ]
    assert by["win"]["reasons"] == [{"reason": "timeout", "count": 1}, {"reason": "unknown", "count": 1}]
    assert out["unknown_reason_games"] == 1

    tl = out["time_losses"]
    assert (tl["count"], tl["daily"], tl["time_wins"], tl["analyzed"]) == (4, 1, 1, 3)
    assert (tl["winning"], tl["balanced"], tl["lost"], tl["holdable"]) == (1, 1, 1, 2)
    assert [e["final_eval_cp"] for e in tl["examples"]] == [30, 400]  # newest first
    assert tl["examples"][0]["final_ply"] == 3

    rh = out["resigned_holdable"]
    assert (rh["resignations"], rh["analyzed"], rh["count"]) == (2, 2, 1)
    assert rh["examples"][0]["final_eval_cp"] == -150

    dw = out["drawn_from_won"]
    assert (dw["draws"], dw["analyzed"], dw["count"]) == (3, 2, 1)
    assert dw["examples"][0]["termination"] == "stalemate"


# --- thinking time -------------------------------------------------------------------------

def test_ratio_bucket_edges() -> None:
    assert [ratio_bucket(r) for r in (0.0, 0.249, 0.25, 0.99, 1.0, 2.0, 9.0)] == [0, 0, 1, 2, 3, 4, 4]


async def test_move_times_quick_errors_and_phases(mem_session: AsyncSession) -> None:  # noqa: F811
    s = mem_session
    pid, pos = await _player(s)
    g = Game(
        player_id=pid, provider="chesscom", provider_game_id="g", pgn="", white_username="w",
        black_username="b", user_color="white", result="*", user_result="loss",
        time_control="600", time_class="rapid", played_at=T0, ply_count=8, analyzed_at=T0,
    )
    s.add(g)
    await s.flush()
    # User (white) moves: 10 s, 30 s, 2 s (a blunder with 9:20 on the clock
    # before it), 38 s (a mistake). Usual time = 20 s; the blunder took a
    # tenth of it, the mistake 1.9 times.
    user = [(1, 10_000, 590_000, "good", "opening"), (3, 30_000, 560_000, "good", "middlegame"),
            (5, 2_000, 558_000, "blunder", "middlegame"), (7, 38_000, 520_000, "mistake", "endgame")]
    for ply, spent, clock, cls, phase in user:
        # The blunder (ply 5) allows mate in three: White-POV evals as stored.
        s.add(GameMove(game_id=g.id, ply=ply, san="x", uci="a2a3", position_before_id=pos,
                       position_after_id=pos, is_user_move=True, clock_remaining_ms=clock,
                       time_spent_ms=spent, classification=cls, phase=phase, cp_loss=0,
                       eval_before_cp=30 if ply == 5 else None,
                       eval_after_cp=-9970 if ply == 5 else None))
        s.add(GameMove(game_id=g.id, ply=ply + 1, san="y", uci="a7a6", position_before_id=pos,
                       position_after_id=pos, is_user_move=False, clock_remaining_ms=clock,
                       time_spent_ms=1, classification="good", phase=phase, cp_loss=0))
    await s.flush()

    out = await get_move_times(s, pid, "rapid")
    assert out["moves"] == 4 and out["games"] == 1
    assert out["usual_times"] == [{"time_control": "600", "moves": 4, "usual_ms": 20_000}]
    assert (out["errors"], out["impulsive_errors"], out["impulsive_with_plenty"]) == (2, 1, 1)
    assert out["impulsive_share"] == 0.5
    assert [b["moves"] for b in out["buckets"]] == [1, 0, 1, 2, 0]
    assert [b["errors"] for b in out["buckets"]] == [1, 0, 0, 1, 0]
    (ex,) = out["examples"]
    assert (ex["ply"], ex["classification"], ex["time_spent_ms"], ex["clock_before_ms"]) == (
        5, "blunder", 2_000, 560_000,
    )
    # The example card's evals are from the user's point of view.
    assert (ex["user_eval_before"], ex["user_eval_after"]) == (30, -9970)
    phases = {p["phase"]: p for p in out["phases"]}
    assert phases["middlegame"]["avg_spent_ms"] == 16_000
    assert phases["middlegame"]["error_rate"] == 0.5
    # 9:50 on the clock before the first middlegame move, 9:18 before the
    # first endgame move.
    assert phases["middlegame"]["clock_at_start_ms"] == 590_000
    assert phases["endgame"]["clock_at_start_fraction"] == round(558_000 / 600_000, 3)
    assert (await get_move_times(s, pid, "blitz"))["moves"] == 0


# --- rating history ------------------------------------------------------------------------

async def test_rating_history_per_tempo(mem_session: AsyncSession) -> None:  # noqa: F811
    s = mem_session
    pid, pos = await _player(s)
    for i, (tc, own, colour) in enumerate([
        ("rapid", 1000, "white"), ("rapid", 1100, "black"), ("rapid", 1050, "white"),
        ("blitz", 900, "white"), ("rapid", None, "white"),
    ]):
        g = await _ended_game(s, pid, pos, result="win", termination="checkmate", user_evals=[0],
                              time_class=tc, color=colour, hours=i)
        if colour == "white":
            g.white_rating = own
        else:
            g.black_rating = own
    await s.flush()
    out = await get_rating_history(s, pid)
    # One series per source and tempo (one source here).
    assert out["providers"] == ["chesscom"]
    assert out["time_classes"] == [
        {"key": "chesscom:rapid", "provider": "chesscom", "time_class": "rapid", "games": 3},
        {"key": "chesscom:blitz", "provider": "chesscom", "time_class": "blitz", "games": 1},
    ]
    assert out["default"] == "chesscom:rapid"
    rapid = out["series"]["chesscom:rapid"]
    assert (rapid["provider"], rapid["time_class"]) == ("chesscom", "rapid")
    assert [p["rating"] for p in rapid["points"]] == [1000, 1100, 1050]
    assert (rapid["change"], rapid["highest"]["rating"], rapid["lowest"]["rating"]) == (50, 1100, 1000)
    only_blitz = await get_rating_history(s, pid, time_class="blitz")
    assert only_blitz["default"] == "chesscom:blitz"
    assert set(only_blitz["series"]) == {"chesscom:blitz"}


# --- punished opponent errors --------------------------------------------------------------

# White to move: Nc7+ forks the king on e8 and the rook on a8.
_FORK_FEN = "r3k3/8/8/1N6/8/8/8/4K3 w - - 0 1"
# White to move with a single legal move (Kxb2).
_FORCED_FEN = "7k/8/8/8/8/8/1r6/K7 w - - 0 1"


async def _position(s: AsyncSession, fen: str, best: str | None = None, pv: str = "") -> uuid.UUID:
    p = Position(fen_key=fen_key(chess.Board(fen)), material=0)
    s.add(p)
    await s.flush()
    if best is not None:
        s.add(PositionEval(position_id=p.id, engine="stockfish", depth=20, eval_cp=500,
                           best_move_uci=best, pv=pv))
        await s.flush()
    return p.id


async def _opportunity(
    s: AsyncSession, pid: uuid.UUID, start: uuid.UUID, faced: uuid.UUID, *,
    opp_cls: str, reply_cls: str | None, hours: int,
) -> Game:
    g = Game(
        player_id=pid, provider="chesscom", provider_game_id=str(uuid.uuid4()), pgn="",
        white_username="w", black_username="b", user_color="white", result="*",
        user_result="win", time_control="600", time_class="rapid",
        played_at=T0 + timedelta(hours=hours), ply_count=3, analyzed_at=T0,
    )
    s.add(g)
    await s.flush()
    rows = [(1, True, "good", start, start), (2, False, opp_cls, start, faced)]
    if reply_cls is not None:
        rows.append((3, True, reply_cls, faced, start))
    for ply, user, cls, before, after in rows:
        s.add(GameMove(game_id=g.id, ply=ply, san=f"m{ply}", uci="a2a3", position_before_id=before,
                       position_after_id=after, is_user_move=user, classification=cls,
                       cp_loss=0, phase="middlegame"))
    await s.flush()
    return g


def test_reply_outcome() -> None:
    assert [reply_outcome(c) for c in ("best", "good", "inaccuracy", "mistake", "blunder", "miss", None)] == [
        "punished", "punished", "partly", "missed", "missed", "missed", None,
    ]


async def test_punishment_counts_and_motifs(mem_session: AsyncSession) -> None:  # noqa: F811
    s = mem_session
    assert is_forced(fen_key(chess.Board(_FORCED_FEN)))
    pid, start = await _player(s)
    fork = await _position(s, _FORK_FEN, best="b5c7", pv="b5c7 e8d7 c7a8")
    forced = await _position(s, _FORCED_FEN, best="a1b2", pv="a1b2")
    await _opportunity(s, pid, start, fork, opp_cls="blunder", reply_cls="best", hours=1)
    await _opportunity(s, pid, start, fork, opp_cls="miss", reply_cls="blunder", hours=2)
    await _opportunity(s, pid, start, fork, opp_cls="mistake", reply_cls="inaccuracy", hours=3)
    await _opportunity(s, pid, start, forced, opp_cls="blunder", reply_cls="best", hours=4)  # forced
    await _opportunity(s, pid, start, fork, opp_cls="blunder", reply_cls=None, hours=5)  # game over
    await _opportunity(s, pid, start, fork, opp_cls="inaccuracy", reply_cls="best", hours=6)  # no error

    out = await get_punishment(s, pid)
    assert (out["opportunities"], out["punished"], out["partly"], out["missed"]) == (3, 1, 1, 1)
    sev = {r["severity"]: r for r in out["by_severity"]}
    assert (sev["blunder"]["opportunities"], sev["blunder"]["punished"]) == (2, 1)
    assert sev["mistake"]["partly"] == 1
    assert [(r["motif"], r["opportunities"]) for r in out["by_motif"]] == [("fork", 3)]
    assert out["with_motif"] == 3
    (ex,) = out["examples"]
    assert (ex["ply"], ex["classification"], ex["best_move_san"], ex["motifs"]) == (3, "blunder", "Nc7+", ["fork"])
    assert (await get_punishment(s, pid, motif="pin"))["examples"] == []


def _fake_punishment(by_motif: dict[str, tuple[int, int]], total: tuple[int, int]) -> typing.Any:
    async def fake(*_a: typing.Any, **kw: typing.Any) -> dict[str, typing.Any]:
        rows = [
            {"motif": m, "opportunities": n, "punished": k, "partly": 0, "missed": n - k}
            for m, (n, k) in by_motif.items()
        ]
        examples = [{"game_id": str(uuid.uuid4()), "ply": 9}] if kw.get("examples") else []
        return {"opportunities": total[0], "punished": total[1], "by_motif": rows, "examples": examples}
    return fake


async def test_tactic_blindspot_becomes_a_comparison_when_a_motif_falls_short(
    mem_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    pid, _ = await _player(mem_session)
    monkeypatch.setattr(rec, "get_punishment", _fake_punishment(
        {"discovered_attack": (40, 6), "fork": (60, 30)}, total=(300, 150),
    ))
    (item,) = await rec._detect_tactic_blindspot(mem_session, pid, since=None, tentative=[])
    ev = item["evidence"]
    assert item["id"] == "tactic_blindspot:found:discovered_attack" and "descriptive" not in item
    assert ev["tested"] and (ev["opportunities"], ev["found"]) == (40, 6)
    assert ev["other_found_rate"] == round(144 / 260, 3)
    assert ev["sample_games"] and ev["opportunities_per_motif"]["fork"]["punished"] == 30
    assert item["severity"] > 0
    assert any("punish=discovered_attack" in a.get("href", "") for a in item["actions"])


async def test_tactic_blindspot_stays_descriptive_without_a_clear_gap(
    mem_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    pid, _ = await _player(mem_session)
    monkeypatch.setattr(rec, "get_punishment", _fake_punishment(
        {"fork": (40, 19)}, total=(300, 150),
    ))
    tentative: list[dict] = []
    assert await rec._detect_tactic_blindspot(mem_session, pid, since=None, tentative=tentative) == []
    assert tentative == []


# --- openings ------------------------------------------------------------------------------

def test_recent_form() -> None:
    assert recent_form(["win"] * 5, 9, 0.5) is None  # too few games
    assert recent_form(["win", "win", "draw", "win", "loss"], 12, 0.5) == {
        "games": 5, "points": 3.5, "score_rate": 0.7, "direction": "up",
    }
    assert recent_form(["loss"] * 5, 12, 0.5)["direction"] == "down"  # type: ignore[index]
    assert recent_form(["win", "loss", "draw", "win", "loss"], 12, 0.5)["direction"] == "flat"  # type: ignore[index]


async def test_opening_stats_carry_opponent_rating_and_recent_form(mem_session: AsyncSession) -> None:  # noqa: F811
    s = mem_session
    pid, pos = await _player(s)
    for i in range(12):
        g = await _ended_game(s, pid, pos, result="win" if i >= 7 else "loss", termination="checkmate",
                              user_evals=[0], hours=i)
        g.opening_name = "Test Opening"
        g.black_rating = 1300 + 10 * i
    await s.flush()
    (row,) = await get_opening_stats(s, pid, min_games=1)
    assert row["avg_opponent_rating"] == 1355
    # Newest five are the five wins; overall 5 of 12.
    assert row["recent_form"] == {"games": 5, "points": 5.0, "score_rate": 1.0, "direction": "up"}


# --- game list -----------------------------------------------------------------------------

async def test_game_list_filters_on_termination(session: AsyncSession) -> None:
    from conftest import make_game, make_player
    from chess_review.api.games import list_games

    player = await make_player(session, "testplayer")
    timeout = await make_game(session, player, ["e4"], user_result="loss")
    timeout.termination = "timeout"
    await make_game(session, player, ["d4"], user_result="loss")  # no stored reason
    await session.commit()

    async def ids(reason: str) -> list[str]:
        out = await list_games(
            player.id, limit=50, offset=0, time_class=None, user_color=None, user_result=None,
            opening_name=None, opening_search=None, eco=None, opp_rating_min=None,
            opp_rating_max=None, user_rating_min=None, user_rating_max=None, endgame=None,
            motif=None, position=None, termination=reason,  # type: ignore[arg-type]
            played_from=None, played_to=None, analyzed=None, sort="played_at", order="desc",
            session=session,
        )
        return [g["termination"] for g in out["games"]]  # type: ignore[index, union-attr]

    assert await ids("timeout") == ["timeout"]
    assert await ids("unknown") == ["unknown"]


async def test_new_columns_exist_on_a_fresh_schema(session: AsyncSession) -> None:
    assert (await session.execute(select(Game.termination))).all() == []
    assert (await session.execute(select(GameMove.time_spent_ms))).all() == []

