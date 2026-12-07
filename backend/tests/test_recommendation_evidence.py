"""The shape of each recommendation kind's ``evidence`` and its links.

The frontend renders ``evidence`` per kind (``pages/Recommendations.tsx``)
from the types in ``frontend/src/api/client.ts``. These tests pin the exact
set of fields every kind delivers, check that the TypeScript types name the
same fields, and that the in-app links point at pages that exist and at the
group of games the item is about. A new kind or a new field fails here until
both sides are updated.
"""

import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import chess
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review.analysis.winning import slip_ply
from chess_review.analytics import recommendations as rec
from chess_review.models import EndgameReach, Game, GameMove, MoveTactic, Position
from chess_review.util.fen import fen_key

from conftest import store_accuracy, store_facts
from test_recommendation_detectors import T0, _game, _player, _vary, mem_session  # noqa: F401

_BUCKET_KEYS = {
    "bucket", "label", "min_fraction", "max_fraction", "sample_size", "games",
    "avg_cpl", "cpl_sd", "cpl_se", "blunder_rate",
}
_COLOR_KEYS = {"games", "wins", "draws", "win_rate", "score_rate", "avg_cpl"}
_OPENING_KEYS = {
    "opening_name", "eco", "color", "games", "wins", "draws", "losses",
    "score_rate", "baseline_score_rate", "score_ci", "avg_cpl", "baseline_cpl",
    "cpl_z", "flagged_on", "ci_confidence", "tests_in_family",
}

# Exact top-level evidence fields per kind (``tentative`` is added on
# second-layer items and checked separately).
EXPECTED: dict[str, set[str]] = {
    "opening_leak": _OPENING_KEYS,
    "anti_repertoire": _OPENING_KEYS,
    "phase_weakness": {
        "phase", "sample_size", "games", "avg_cpl", "other_phases_cpl", "ratio",
        "diff_se", "z", "z_needed", "blunder_rate", "mistake_rate",
        "inaccuracy_rate", "baseline_cpl",
    },
    "phase_vs_peer": {
        "phase", "user_avg_cpl", "opponent_avg_cpl", "delta_cp", "delta_se", "z",
        "z_needed", "user_moves", "opponent_moves", "games",
    },
    "time_pressure": {
        "time_class", "worst_bucket", "reference_bucket", "ratio", "diff_se", "z",
        "z_needed", "min_moves_per_bucket",
    },
    "rating_wall": {
        "bucket", "low", "high", "games", "wins", "draws", "losses", "score_rate",
        "expected_score_rate", "points", "expected_points", "score_ci",
        "ci_confidence", "tests_in_family", "avg_own_rating", "avg_opponent_rating",
        "avg_cpl", "baseline_cpl", "mode", "provider",
    },
    "color_asymmetry": {
        "weaker_color", "white", "black", "gap_pct", "z", "p_value", "alpha_two_sided",
    },
    "missed_wins": {
        "winning_positions", "converted", "drawn", "lost", "missed",
        "conversion_rate", "conversion_ci", "ci_confidence", "reference_rate",
        "threshold_cp", "min_plies", "sample_games",
    },
    "endgame_pattern": {
        "bucket", "reached", "converted", "drawn", "score_rate",
        "baseline_score_rate", "score_ci", "ci_confidence", "tests_in_family",
        "lost_the_win", "avg_cp_at_entry",
    },
    "tactic_blindspot": {
        "motif", "moves", "games_affected", "share_of_missed_tactic_moves",
        "total_missed_tactic_moves", "avg_cp_loss", "moves_per_motif",
        "tested", "opportunities_per_motif", "opportunities", "found", "found_rate",
        "other_found_rate", "found_rate_ci", "ci_confidence", "tests_in_family",
        "sample_games",
    },
    "time_losses": {
        "time_losses", "time_wins", "decided_on_time", "loss_share", "loss_share_ci",
        "ci_confidence", "reference_share", "min_share", "clocked_games",
        "holdable_time_losses", "holdable_samples",
    },
    "blunder_pattern": {
        "total_blunders", "hung_piece_blunders", "hung_rate", "hung_rate_ci",
        "ci_confidence", "reference_rate", "games_affected", "sample_games",
    },
    "time_of_day": {
        "worst_bucket_local_start_hour", "worst_bucket_label", "worst_bucket_games",
        "worst_bucket_cpl", "other_hours_games", "other_hours_cpl", "bucket_hours",
        "ratio", "diff_se", "z", "z_needed", "tests_in_family",
    },
    "tilt": {
        "post_loss_avg_accuracy", "post_loss_sample", "post_win_or_draw_avg_accuracy",
        "post_win_or_draw_sample", "gap_points", "gap_se", "z", "z_needed",
        "session_gap_minutes",
    },
}

_TENTATIVE_KEYS = {
    "p_value", "p_needed", "z", "z_needed", "two_sided", "sample", "sample_needed",
    "sample_unit", "tests_in_family", "noise_floor_p",
}

# Pages of the app (App.tsx) an in-app action may point at.
_APP_PAGES = {
    "games", "openings", "phases", "time", "accuracy", "ratings",
    "recommendations", "tactics", "endgames", "endings", "practice",
}

_REC_SOURCE = Path(rec.__file__).read_text(encoding="utf-8")
_CLIENT_TS = Path(__file__).resolve().parents[2] / "frontend" / "src" / "api" / "client.ts"


def test_every_kind_in_the_detectors_is_covered() -> None:
    """Item dicts are the ones whose "kind" is followed by the title (action
    dicts continue with a "label")."""
    kinds = set(re.findall(
        r'"kind": "(\w+)",\s*(?:"descriptive": True,\s*)?"title"', _REC_SOURCE,
    ))
    assert kinds == set(EXPECTED)


# --- one item per kind ---------------------------------------------------------------------

async def _opening_leak(s: AsyncSession) -> tuple[uuid.UUID, list[dict]]:
    pid, pos = await _player(s)
    for i, res in enumerate(["win"] * 14 + ["loss"] * 6):
        await _game(s, pid, pos, opening="Good", result=res, played_at=T0 + timedelta(hours=i))
    for i in range(12):
        await _game(s, pid, pos, opening="Bad", result="loss", played_at=T0 + timedelta(hours=100 + i))
    base = await rec._player_baseline(s, pid, None)
    t: list[dict] = []
    out = await rec._detect_opening_leaks(s, pid, base, base["games"], since=None, tentative=t)
    return pid, out + t


async def _anti_repertoire(s: AsyncSession) -> tuple[uuid.UUID, list[dict]]:
    pid, pos = await _player(s)
    for i in range(30):
        await _game(s, pid, pos, opening="Main", result="win", played_at=T0 + timedelta(hours=i))
    for i in range(4):
        await _game(s, pid, pos, opening="Rare", result="loss", played_at=T0 + timedelta(hours=100 + i))
    base = await rec._player_baseline(s, pid, None)
    t: list[dict] = []
    out = await rec._detect_anti_repertoire(s, pid, base, since=None, skip_keys=set(), tentative=t)
    return pid, out + t


async def _phase_weakness(s: AsyncSession) -> tuple[uuid.UUID, list[dict]]:
    pid, pos = await _player(s)
    for i in range(15):
        await _game(s, pid, pos, phase="middlegame", user_cpl=_vary(20, i, 5),
                    played_at=T0 + timedelta(hours=i))
        await _game(s, pid, pos, phase="endgame", user_cpl=_vary(120, i, 30),
                    played_at=T0 + timedelta(hours=50 + i))
    base = await rec._player_baseline(s, pid, None)
    t: list[dict] = []
    out = await rec._detect_phase_weakness(s, pid, base, since=None, tentative=t)
    return pid, out + t


async def _phase_vs_peer(s: AsyncSession) -> tuple[uuid.UUID, list[dict]]:
    pid, pos = await _player(s)
    for i in range(30):
        await _game(s, pid, pos, phase="endgame", user_cpl=[60 + (i % 3 - 1) * 5] * 5,
                    opp_cpl=[20 + (i % 2) * 4 - 2] * 5, played_at=T0 + timedelta(hours=i))
    t: list[dict] = []
    out = await rec._detect_phase_vs_peer(s, pid, since=None, tentative=t)
    return pid, out + t


async def _time_pressure(s: AsyncSession) -> tuple[uuid.UUID, list[dict]]:
    pid, pos = await _player(s)
    for i in range(12):
        await _game(s, pid, pos, user_cpl=_vary(20, i, 5), clock_ms=150_000,
                    played_at=T0 + timedelta(hours=i))
    for i in range(10):
        await _game(s, pid, pos, user_cpl=_vary(150, i, 40), clock_ms=5_000,
                    played_at=T0 + timedelta(days=2, hours=i))
    t: list[dict] = []
    out = await rec._detect_time_pressure(s, pid, since=None, tentative=t)
    return pid, out + t


async def _rating_wall(s: AsyncSession) -> tuple[uuid.UUID, list[dict]]:
    pid, pos = await _player(s)
    for i in range(20):
        await _game(s, pid, pos, result="loss", opp_rating=1700, played_at=T0 + timedelta(hours=i))
    base = await rec._player_baseline(s, pid, None)
    t: list[dict] = []
    out = await rec._detect_rating_walls(s, pid, base, since=None, tentative=t)
    return pid, out + t


async def _color_asymmetry(s: AsyncSession) -> tuple[uuid.UUID, list[dict]]:
    pid, pos = await _player(s)
    for color, wins in (("white", 15), ("black", 5)):
        for i in range(20):
            await _game(s, pid, pos, color=color, result="win" if i < wins else "loss",
                        played_at=T0 + timedelta(hours=i, minutes=1 if color == "black" else 0))
    t: list[dict] = []
    out = await rec._detect_color_asymmetry(s, pid, since=None, tentative=t)
    return pid, out + t


async def _won_game(s: AsyncSession, pid: uuid.UUID, pos: uuid.UUID, result: str,
                    played_at: datetime, miss_at: int | None) -> Game:
    """A game (user white) at +3 for eight plies; the user move at
    ``miss_at`` is labelled a miss."""
    game = Game(
        player_id=pid, provider="chesscom", provider_game_id=str(uuid.uuid4()),
        pgn="", white_username="w", black_username="b", user_color="white",
        white_rating=1500, black_rating=1500, result="*", user_result=result,
        time_control="180", time_class="blitz", played_at=played_at, ply_count=10,
        analyzed_at=datetime.now(timezone.utc),
    )
    s.add(game)
    await s.flush()
    for ply in range(1, 11):
        user = ply % 2 == 1
        s.add(GameMove(
            game_id=game.id, ply=ply, san="x", uci="a2a3",
            position_before_id=pos, position_after_id=pos, is_user_move=user,
            cp_loss=0, classification="miss" if ply == miss_at else "good",
            eval_before_cp=300, eval_after_cp=300 if ply < 9 else -300,
            clock_remaining_ms=150_000, phase="middlegame",
        ))
    await s.flush()
    await store_accuracy(s, game)
    await store_facts(s, game)
    return game


async def _missed_wins(s: AsyncSession) -> tuple[uuid.UUID, list[dict]]:
    pid, pos = await _player(s)
    await _won_game(s, pid, pos, "win", T0, None)
    for i in range(6):
        await _won_game(s, pid, pos, "loss" if i % 2 else "draw",
                        T0 + timedelta(hours=1 + i), miss_at=9)
    t: list[dict] = []
    out = await rec._detect_missed_wins(s, pid, since=None, tentative=t)
    return pid, out + t


async def _endgame_pattern(s: AsyncSession) -> tuple[uuid.UUID, list[dict]]:
    pid, pos = await _player(s)
    h = 0
    for bucket, res, n in (("KRvK", "loss", 6), ("KPvK", "win", 20)):
        for _ in range(n):
            g = await _game(s, pid, pos, result=res, played_at=T0 + timedelta(hours=h))
            s.add(EndgameReach(game_id=g.id, entry_ply=1, bucket=bucket,
                               user_cp_at_entry=500, converted=res == "win"))
            h += 1
    await s.flush()
    t: list[dict] = []
    out = await rec._detect_endgame_pattern(s, pid, since=None, tentative=t)
    return pid, out + t


async def _tactic_blindspot(s: AsyncSession) -> tuple[uuid.UUID, list[dict]]:
    pid, pos = await _player(s)
    for i in range(10):
        g = await _game(s, pid, pos, played_at=T0 + timedelta(hours=i))
        move = (await s.execute(
            GameMove.__table__.select().where(GameMove.game_id == g.id, GameMove.ply == 1)
        )).first()
        assert move is not None
        s.add(MoveTactic(game_move_id=move.id, motif="fork"))
    await s.flush()
    return pid, await rec._detect_tactic_blindspot(s, pid, since=None)


# Undefended knight left en prise to a bishop (a hung piece).
_HUNG_BEFORE = "6k1/1b3ppp/8/8/8/2N5/5PPP/6K1 w - - 0 1"


async def _blunder_pattern(s: AsyncSession) -> tuple[uuid.UUID, list[dict]]:
    pid, pos = await _player(s)
    board = chess.Board(_HUNG_BEFORE)
    before = Position(fen_key=fen_key(board), material=0)
    move = board.parse_san("Nd5")
    board.push(move)
    after = Position(fen_key=fen_key(board), material=0)
    s.add_all([before, after])
    await s.flush()
    games = []
    for i in range(20):
        g = await _game(s, pid, pos, user_cpl=(), played_at=T0 + timedelta(hours=i))
        s.add(GameMove(
            game_id=g.id, ply=7, san="Nd5", uci=move.uci(),
            position_before_id=before.id, position_after_id=after.id,
            is_user_move=True, cp_loss=320, classification="blunder",
            eval_before_cp=0, eval_after_cp=-320, phase="middlegame",
        ))
        games.append(g)
    await store_facts(s, *games)
    base = await rec._player_baseline(s, pid, None)
    t: list[dict] = []
    out = await rec._detect_blunder_pattern(s, pid, base, since=None, tentative=t)
    return pid, out + t


async def _time_of_day(s: AsyncSession) -> tuple[uuid.UUID, list[dict]]:
    pid, pos = await _player(s)
    day = datetime(2026, 3, 1, tzinfo=timezone.utc)
    for i in range(10):
        d = day + timedelta(days=i)
        await _game(s, pid, pos, user_cpl=_vary(100, i, 20), played_at=d.replace(hour=3))
        await _game(s, pid, pos, user_cpl=_vary(100, i, 20), played_at=d.replace(hour=4))
        await _game(s, pid, pos, user_cpl=_vary(20, i, 5), played_at=d.replace(hour=13))
    t: list[dict] = []
    out = await rec._detect_time_of_day(s, pid, since=None, tz=timezone.utc, tentative=t)
    return pid, out + t


async def _tilt(s: AsyncSession) -> tuple[uuid.UUID, list[dict]]:
    pid, pos = await _player(s)
    t0 = T0
    for i in range(24):
        after_loss = i % 2 == 0
        await _game(s, pid, pos, result="loss" if after_loss else "draw",
                    time_class="rapid", played_at=t0)
        await _game(s, pid, pos, result="unknown", time_class="rapid",
                    user_cpl=_vary(200 if after_loss else 15, i, 10),
                    played_at=t0 + timedelta(minutes=20))
        t0 += timedelta(hours=3)
    t: list[dict] = []
    out = await rec._detect_tilt(s, pid, since=None, tentative=t)
    return pid, out + t


async def _time_losses(s: AsyncSession) -> tuple[uuid.UUID, list[dict]]:
    """12 games decided on time, 10 of them lost; every loss ends level."""
    pid, pos = await _player(s)
    for i in range(12):
        g = await _game(s, pid, pos, result="loss" if i < 10 else "win",
                        played_at=T0 + timedelta(hours=i))
        g.termination = "timeout"
        g.ply_count = 7  # the last stored move (user, eval -0.20)
    for i in range(5):
        g = await _game(s, pid, pos, played_at=T0 + timedelta(days=2, hours=i))
        g.termination = "checkmate"
    await s.flush()
    t: list[dict] = []
    out = await rec._detect_time_losses(s, pid, since=None, tentative=t)
    return pid, out + t


_SCENARIOS = {
    "opening_leak": _opening_leak,
    "anti_repertoire": _anti_repertoire,
    "phase_weakness": _phase_weakness,
    "phase_vs_peer": _phase_vs_peer,
    "time_pressure": _time_pressure,
    "rating_wall": _rating_wall,
    "color_asymmetry": _color_asymmetry,
    "missed_wins": _missed_wins,
    "endgame_pattern": _endgame_pattern,
    "tactic_blindspot": _tactic_blindspot,
    "blunder_pattern": _blunder_pattern,
    "time_of_day": _time_of_day,
    "tilt": _tilt,
    "time_losses": _time_losses,
}


def test_every_kind_has_a_scenario() -> None:
    assert set(_SCENARIOS) == set(EXPECTED)


@pytest.mark.parametrize("kind", sorted(EXPECTED))
async def test_evidence_shape(mem_session: AsyncSession, kind: str) -> None:  # noqa: F811
    pid, items = await _SCENARIOS[kind](mem_session)
    items = [i for i in items if i["kind"] == kind]
    assert items, f"scenario for {kind} produced no item"
    for item in items:
        ev = item["evidence"]
        assert set(ev) - {"tentative"} == EXPECTED[kind]
        if item.get("layer") == "tentative":
            extra = {"arm"} if kind in ("opening_leak", "anti_repertoire") else set()
            assert set(ev["tentative"]) - extra == _TENTATIVE_KEYS
        else:
            assert "tentative" not in ev
        if kind == "time_pressure":
            assert set(ev["worst_bucket"]) == _BUCKET_KEYS
            assert set(ev["reference_bucket"]) == _BUCKET_KEYS
        if kind == "color_asymmetry":
            assert set(ev["white"]) == _COLOR_KEYS
            assert set(ev["black"]) == _COLOR_KEYS
        if kind == "time_losses":
            assert ev["holdable_samples"]
            for sample in ev["holdable_samples"]:
                assert set(sample) == {"game_id", "final_ply"}
                uuid.UUID(sample["game_id"])
        if kind in ("missed_wins", "blunder_pattern"):
            assert ev["sample_games"]
            for sample in ev["sample_games"]:
                assert set(sample) == {"game_id", "move_ply"}
                uuid.UUID(sample["game_id"])
                assert isinstance(sample["move_ply"], int) and sample["move_ply"] >= 1
        _check_actions(item, pid)


def _check_actions(item: dict, pid: uuid.UUID) -> None:
    for action in item["actions"]:
        assert set(action) <= {"kind", "label", "href", "external"}
        href = action.get("href")
        if not href or action.get("external"):
            continue
        parts = urlsplit(href)
        prefix = f"/players/{pid}/"
        assert parts.path.startswith(prefix), href
        page = parts.path[len(prefix):]
        assert page in _APP_PAGES, href
        assert page != "opening-stats"


def _games_link(item: dict) -> dict[str, list[str]]:
    (href,) = [
        a["href"] for a in item["actions"]
        if a.get("href") and urlsplit(a["href"]).path.endswith("/games")
    ]
    query = parse_qs(urlsplit(href).query)
    assert query.pop("analyzed") == ["yes"]
    return query


async def test_group_links_filter_the_game_list(mem_session: AsyncSession) -> None:  # noqa: F811
    _, (leak,) = await _opening_leak(mem_session)
    assert _games_link(leak) == {"openingName": ["Bad"], "color": ["white"]}

    _, (wall,) = await _rating_wall(mem_session)
    # The ratings are one source's scale: the list stays on that source.
    assert _games_link(wall) == {
        "oppMin": ["1600"], "oppMax": ["1800"], "result": ["loss"], "provider": ["chesscom"],
    }
    assert (wall["evidence"]["low"], wall["evidence"]["high"]) == (1600, 1800)

    _, (color,) = await _color_asymmetry(mem_session)
    assert _games_link(color) == {"color": ["black"]}

    _, (endgame,) = await _endgame_pattern(mem_session)
    assert _games_link(endgame) == {"endgame": ["KRvK"]}

    _, (tactic,) = await _tactic_blindspot(mem_session)
    assert _games_link(tactic) == {"motif": ["fork"]}

    _, (losses,) = await _time_losses(mem_session)
    assert _games_link(losses) == {"termination": ["timeout"], "result": ["loss"]}


async def test_missed_wins_samples_are_missed_games_at_the_slip(mem_session: AsyncSession) -> None:  # noqa: F811
    _, (item,) = await _missed_wins(mem_session)
    samples = item["evidence"]["sample_games"]
    assert len(samples) == rec.MISSED_WINS_SAMPLES
    games = {
        str(g.id): g.user_result
        for g in (await mem_session.execute(Game.__table__.select())).all()
    }
    # Newest first, never the converted game, at the labelled miss.
    assert all(games[sm["game_id"]] in ("draw", "loss") for sm in samples)
    assert all(sm["move_ply"] == 9 for sm in samples)


def test_slip_ply_prefers_a_miss_then_a_blunder() -> None:
    moves = [(1, "good"), (3, "inaccuracy"), (5, "blunder"), (7, "miss")]
    assert slip_ply(moves, 1) == 7
    assert slip_ply(moves[:3], 1) == 5
    assert slip_ply(moves[:2], 1) == 3
    assert slip_ply([(1, "good")], 4) == 4
    # Nothing before the won position counts.
    assert slip_ply([(1, "blunder"), (9, "good")], 5) == 5


# --- the TypeScript types name the same fields ---------------------------------------------

def _ts_interface_fields(source: str, name: str) -> set[str]:
    match = re.search(rf"export interface {name} \{{(.*?)\n\}}", source, re.S)
    assert match, f"interface {name} not found in client.ts"
    return set(re.findall(r"^  (\w+)\??:", match.group(1), re.M))


@pytest.mark.skipif(not _CLIENT_TS.exists(), reason="frontend sources not present")
def test_typescript_evidence_types_match() -> None:
    source = _CLIENT_TS.read_text(encoding="utf-8")
    # Each kind's member of the Recommendation union: { kind: 'x'; evidence: T }
    members = dict(re.findall(r"\{ kind: '(\w+)'; evidence: (\w+) \}", source))
    assert set(members) == set(EXPECTED)
    for kind, interface in members.items():
        fields = _ts_interface_fields(source, interface) - {"tentative"}
        assert fields == EXPECTED[kind], kind
    assert _ts_interface_fields(source, "TimePressureBucket") == _BUCKET_KEYS
    assert _ts_interface_fields(source, "ColorSplitEvidence") == _COLOR_KEYS
    assert _ts_interface_fields(source, "TentativeEvidence") == _TENTATIVE_KEYS | {"arm"}
    assert _ts_interface_fields(source, "SampleGame") == {"game_id", "move_ply"}
    assert _ts_interface_fields(source, "EndingSample") == {"game_id", "final_ply"}


async def test_group_items_link_to_practice(mem_session: AsyncSession) -> None:  # noqa: F811
    """An opening, phase or motif item offers "Practice these" with its group
    as the Practice page's filter."""

    def practice_query(item: dict) -> dict[str, list[str]]:
        (href,) = [a["href"] for a in item["actions"] if a["kind"] == "practice"]
        assert urlsplit(href).path.endswith("/practice")
        return parse_qs(urlsplit(href).query)

    _, (leak,) = await _opening_leak(mem_session)
    assert practice_query(leak) == {"opening": ["Bad"], "color": ["white"]}
    _, phase_items = await _phase_weakness(mem_session)
    assert practice_query(phase_items[0]) == {"phase": [phase_items[0]["evidence"]["phase"]]}
    _, (tactic,) = await _tactic_blindspot(mem_session)
    assert practice_query(tactic) == {"motif": [tactic["evidence"]["motif"]]}
