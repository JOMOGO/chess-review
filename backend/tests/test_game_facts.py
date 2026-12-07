"""Facts the recommendations read instead of recomputing them per request:
the user's first won position per game (``WonPosition``) and, per user
blunder or miss, the material left hanging (``GameMove.hung_piece_loss``).

They are written where the game is classified (the analysis, a
re-analysis, the re-classify migrations), go with the game's analysis
(reset, account removal) and are backfilled by migration 22. The missed-wins
and hung-piece detectors must say exactly what they said when they computed
everything from the moves: ``_old_missed_wins`` and ``_old_blunder_pattern``
below are the detectors as they were, kept here as the reference.
"""

import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import chess
import pytest
from sqlalchemy import and_, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import aliased

from chess_review import migrations
from chess_review.analysis.motifs import _PIECE_VALUE
from chess_review.analysis.winning import WINNING_CP, WON_MIN_PLIES, won_run_starts
from chess_review.analytics import recommendations as rec
from chess_review.analytics.common import decided_sql
from chess_review.analytics.stats import (
    cohens_h,
    p_lower,
    p_upper,
    proportion_score_test,
    wilson_interval,
    z_for_one_sided,
)
from chess_review.api import players as players_api
from chess_review.config import settings
from chess_review.db import Base, async_session, engine as app_engine
from chess_review.models import Game, GameMove, ImportJob, Position, WonPosition
from chess_review.taskqueue import tasks
from chess_review.taskqueue.manager import JobState
from chess_review.util.fen import fen_key

from conftest import make_game, make_player, store_accuracy, store_facts
from test_analysis_pipeline import FakeOrchestrator


# --- the detectors as they were (reference) ---------------------------------------

_SLIP_ORDER = (("miss",), ("blunder", "mistake"), ("inaccuracy",))


def _old_slip_ply(user_moves: list[tuple[int, str | None]], won_from: int) -> int:
    for labels in _SLIP_ORDER:
        for ply, classification in user_moves:
            if ply >= won_from and classification in labels:
                return ply
    return won_from


def _old_hung_net_loss(board: chess.Board, user_colour: chess.Color, captured_value: int) -> int:
    cheapest: dict[chess.Square, int] = {}
    for mv in board.legal_moves:
        capturer = board.piece_at(mv.from_square)
        if capturer is None:
            continue
        v = _PIECE_VALUE[capturer.piece_type]
        if mv.to_square not in cheapest or v < cheapest[mv.to_square]:
            cheapest[mv.to_square] = v
    worst = 0
    for sq, attacker_value in cheapest.items():
        piece = board.piece_at(sq)
        if piece is None or piece.color != user_colour:
            continue
        if piece.piece_type in (chess.PAWN, chess.KING):
            continue
        value = _PIECE_VALUE[piece.piece_type]
        defended = bool(board.attackers(user_colour, sq))
        loss = max(0, value - attacker_value) if defended else value
        worst = max(worst, loss)
    return worst - captured_value


def _old_captured_value(fen_before: str | None, uci: str | None) -> int:
    if not fen_before or not uci:
        return 0
    try:
        board = chess.Board(fen_before + " 0 1")
        move = chess.Move.from_uci(uci)
    except (ValueError, IndexError):
        return 0
    if board.is_en_passant(move):
        return _PIECE_VALUE[chess.PAWN]
    victim = board.piece_at(move.to_square)
    if victim is None or victim.color == board.turn:
        return 0
    return _PIECE_VALUE[victim.piece_type]


def _old_is_hung_piece_blunder(fen_after: str, user_is_white: bool, captured_value: int = 0) -> bool:
    try:
        board = chess.Board(fen_after + " 0 1")
    except (ValueError, IndexError):
        return False
    user_colour = chess.WHITE if user_is_white else chess.BLACK
    if board.turn == user_colour:
        return False
    return _old_hung_net_loss(board, user_colour, captured_value) >= rec.HUNG_MIN_NET_LOSS


async def _old_missed_wins(
    session: AsyncSession, player_id: uuid.UUID, since: datetime | None,
    until: datetime | None = None, time_class: str | None = None,
    tentative: list[dict] | None = None,
) -> list[dict]:
    filters = [Game.player_id == player_id, Game.analyzed_at.isnot(None), decided_sql()]
    filters += rec._window(since, until, time_class)
    rows = (await session.execute(
        select(Game.id, Game.user_color, Game.user_result, Game.played_at)
        .where(and_(*filters))
        .order_by(Game.played_at.desc())
    )).all()
    if not rows:
        return []
    moves = (await session.execute(
        select(
            GameMove.game_id, GameMove.ply, GameMove.eval_after_cp,
            GameMove.is_user_move, GameMove.classification,
        )
        .join(Game, Game.id == GameMove.game_id)
        .where(and_(*filters))
        .order_by(GameMove.game_id, GameMove.ply)
    )).all()
    color_by_game = {r.id: r.user_color for r in rows}
    evals_by_game: dict[uuid.UUID, list[tuple[int, int | None]]] = {}
    user_moves_by_game: dict[uuid.UUID, list[tuple[int, str | None]]] = {}
    for gid, ply, eval_cp, is_user, classification in moves:
        sign = 1 if color_by_game[gid] == "white" else -1
        evals_by_game.setdefault(gid, []).append(
            (ply, None if eval_cp is None else sign * eval_cp)
        )
        if is_user:
            user_moves_by_game.setdefault(gid, []).append((ply, classification))
    winning_games: list[uuid.UUID] = []
    missed_samples: list[dict[str, Any]] = []
    converted = drawn = lost = 0
    for r in rows:
        starts = won_run_starts(evals_by_game.get(r.id, []))
        if not any(s is not None for s in starts):
            continue
        winning_games.append(r.id)
        if r.user_result == "win":
            converted += 1
            continue
        if r.user_result == "draw":
            drawn += 1
        else:
            lost += 1
        if len(missed_samples) < rec.MISSED_WINS_SAMPLES:
            first_won = next(s for s in starts if s is not None)
            missed_samples.append({
                "game_id": str(r.id),
                "move_ply": _old_slip_ply(user_moves_by_game.get(r.id, []), first_won),
            })
    n = len(winning_games)
    if n < rec.MISSED_WINS_MIN_GAMES:
        return []
    conversion = converted / n
    lo, hi = wilson_interval(converted, n, z_for_one_sided(rec.ALPHA))
    confirmed = hi < rec.MISSED_WINS_FLOOR
    p = p_lower(proportion_score_test(converted, n, rec.MISSED_WINS_FLOOR))
    if not confirmed and (
        tentative is None or conversion >= rec.MISSED_WINS_FLOOR or p >= rec.TENTATIVE_MAX_P
    ):
        return []
    severity = rec._severity(cohens_h(rec.MISSED_WINS_FLOOR, conversion))
    volume = rec._share(n, len(rows))
    item = {
        "id": "missed_wins",
        "kind": "missed_wins",
        "title": "You're leaving winning positions on the board",
        "summary": (
            f"Converted only {conversion * 100:.0f}% (plausible range "
            f"{lo * 100:.0f}-{hi * 100:.0f}%) of {n} games where you held "
            f"+{WINNING_CP / 100:.1f} or more for {WON_MIN_PLIES} plies: "
            f"{converted}W / {drawn}D / {lost}L."
        ),
        "score": rec._score(severity, volume),
        "severity": round(severity, 3),
        "volume": round(volume, 3),
        "evidence": {
            "winning_positions": n, "converted": converted, "drawn": drawn, "lost": lost,
            "missed": drawn + lost, "conversion_rate": round(conversion, 3),
            "conversion_ci": [round(lo, 3), round(hi, 3)],
            "ci_confidence": rec._confidence(rec.ALPHA),
            "reference_rate": rec.MISSED_WINS_FLOOR, "threshold_cp": WINNING_CP,
            "min_plies": WON_MIN_PLIES, "sample_games": missed_samples,
        },
        "actions": [
            {
                "kind": "puzzle_theme",
                "label": "Solve Lichess 'endgame' puzzles",
                "href": rec._lichess_puzzle_url("endgame"),
                "external": True,
            },
            {
                "kind": "view_phase",
                "label": "Open Phase dashboard (endgame breakdown)",
                "href": f"/players/{player_id}/phases",
            },
        ],
    }
    if confirmed:
        return [item]
    if tentative is not None:
        info = rec._tentative_evidence(
            p_value=p, p_needed=rec.ALPHA, sample=n, sample_needed=rec.MISSED_WINS_MIN_GAMES,
        )
        tentative.append(rec._as_tentative(
            item, info, title="You may be leaving winning positions on the board",
        ))
    return []


async def _old_blunder_pattern(
    session: AsyncSession, player_id: uuid.UUID, baseline: dict, since: datetime | None,
    until: datetime | None = None, time_class: str | None = None,
    tentative: list[dict] | None = None,
) -> list[dict]:
    filters = [
        GameMove.is_user_move.is_(True),
        GameMove.classification.in_(("blunder", "miss")),
        Game.player_id == player_id,
        Game.analyzed_at.isnot(None),
    ]
    filters += rec._window(since, until, time_class)
    before = aliased(Position)
    rows = (await session.execute(
        select(
            GameMove.game_id, GameMove.ply, GameMove.uci,
            before.fen_key.label("fen_before"), Position.fen_key.label("fen_after"),
            Game.user_color,
        )
        .join(Game, GameMove.game_id == Game.id)
        .join(Position, GameMove.position_after_id == Position.id)
        .join(before, GameMove.position_before_id == before.id)
        .where(and_(*filters))
        .order_by(Game.played_at.desc(), GameMove.ply)
    )).all()
    total = len(rows)
    if total < rec.BLUNDER_PATTERN_TENTATIVE_MIN_BLUNDERS:
        return []
    hung = 0
    hung_games: set[uuid.UUID] = set()
    samples: list[dict[str, Any]] = []
    for r in rows:
        captured = _old_captured_value(r.fen_before, r.uci)
        if _old_is_hung_piece_blunder(r.fen_after, r.user_color == "white", captured):
            hung += 1
            if len(samples) < 3 and r.game_id not in hung_games:
                samples.append({"game_id": str(r.game_id), "move_ply": r.ply})
            hung_games.add(r.game_id)
    rate = hung / total
    lo, hi = wilson_interval(hung, total, z_for_one_sided(rec.ALPHA))
    confirmed = total >= rec.BLUNDER_PATTERN_MIN_BLUNDERS and lo > rec.BLUNDER_PATTERN_HUNG_FLOOR
    p = p_upper(proportion_score_test(hung, total, rec.BLUNDER_PATTERN_HUNG_FLOOR))
    if not confirmed and (
        tentative is None or rate <= rec.BLUNDER_PATTERN_HUNG_FLOOR or p >= rec.TENTATIVE_MAX_P
    ):
        return []
    severity = rec._severity(cohens_h(rate, rec.BLUNDER_PATTERN_HUNG_FLOOR))
    volume = rec._share(len(hung_games), baseline["games"])
    item = {
        "id": "blunder_pattern:hung_piece",
        "kind": "blunder_pattern",
        "title": "Your blunders are mostly hanging pieces",
        "summary": (
            f"{hung} of your {total} blunders ({rate * 100:.0f}%, plausible range "
            f"{lo * 100:.0f}-{hi * 100:.0f}%) left a piece that the opponent could "
            f"simply win, in {len(hung_games)} games. Basic-safety drills will beat "
            f"deep tactics here."
        ),
        "score": rec._score(severity, volume),
        "severity": round(severity, 3),
        "volume": round(volume, 3),
        "evidence": {
            "total_blunders": total, "hung_piece_blunders": hung,
            "hung_rate": round(rate, 3), "hung_rate_ci": [round(lo, 3), round(hi, 3)],
            "ci_confidence": rec._confidence(rec.ALPHA),
            "reference_rate": rec.BLUNDER_PATTERN_HUNG_FLOOR,
            "games_affected": len(hung_games), "sample_games": samples,
        },
        "actions": [
            {
                "kind": "puzzle_theme",
                "label": "Solve Lichess 'hanging piece' puzzles",
                "href": rec._lichess_puzzle_url("hangingPiece"),
                "external": True,
            },
            {
                "kind": "habit",
                "label": "Before every move: ask 'what does this piece attack?'",
            },
        ],
    }
    if confirmed:
        return [item]
    if tentative is not None:
        info = rec._tentative_evidence(
            p_value=p, p_needed=rec.ALPHA, sample=total,
            sample_needed=rec.BLUNDER_PATTERN_MIN_BLUNDERS, unit="blunders",
        )
        tentative.append(rec._as_tentative(
            item, info, title="Your blunders may be mostly hanging pieces",
        ))
    return []


# --- seeded games -----------------------------------------------------------------

T0 = datetime(2026, 2, 1, 12, 0, tzinfo=timezone.utc)

# User White: 5.Ng5 leaves the knight to the queen on d8 (undefended: 320).
KNIGHT_TO_QUEEN = ["e4", "e5", "Nf3", "d6", "Ng5"]
# Two hung pieces in one game: 5.Ng5 and 7.Ba6 (bishop to the b7 pawn).
TWO_HUNG = ["e4", "e5", "Nf3", "d6", "Ng5", "Nc6", "Ba6"]
# 5.exd6 en passant: the capture credit (a pawn) makes the net loss negative.
EN_PASSANT = ["e4", "a6", "e5", "d5", "exd6"]
# User Black: 2...Ng4 leaves the knight to the queen on d1.
BLACK_KNIGHT = ["e4", "Nf6", "Nc3", "Ng4"]
# An even trade (4.Bxc6 dxc6 would follow): not a hung piece.
TRADE = ["e4", "e5", "Nf3", "Nc6", "Bb5", "a6", "Bxc6"]


async def _seed(
    s: AsyncSession, player: Any, sans: list[str], *, color: str = "white",
    result: str = "loss", played_at: datetime, time_class: str = "blitz",
    evals: list[int | None] | None = None, grades: dict[int, str] | None = None,
) -> Game:
    """An analysed game with the given White-POV eval after each ply and
    the given grades (``ply -> classification``, the rest "good")."""
    game = await make_game(
        s, player, sans, user_color=color, played_at=played_at, user_result=result,
        analyzed=True, time_class=time_class,
    )
    moves = (await s.execute(
        select(GameMove).where(GameMove.game_id == game.id).order_by(GameMove.ply)
    )).scalars().all()
    evals = evals if evals is not None else [0] * len(sans)
    for m, cp in zip(moves, evals):
        m.eval_before_cp = 0
        m.eval_after_cp = cp
        m.classification = (grades or {}).get(m.ply, "good")
        m.cp_loss = 300 if m.classification in ("blunder", "miss", "mistake") else 0
        m.phase = "opening"
    await s.flush()
    await store_accuracy(s, game)
    return game


async def _seed_player(s: AsyncSession) -> tuple[Any, list[Game]]:
    """Games covering every path of both detectors."""
    player = await make_player(s, username=f"facts-{uuid.uuid4().hex[:6]}")
    games: list[Game] = []
    h = 0

    async def add(sans: list[str], **kw: Any) -> None:
        nonlocal h
        games.append(await _seed(s, player, sans, played_at=T0 + timedelta(hours=h), **kw))
        h += 1

    won = [300, 300, 300, 300, -50]
    for i in range(6):
        # Held +3 for four plies, then the hung knight is graded a miss.
        await add(KNIGHT_TO_QUEEN, evals=won, grades={5: "miss"},
                  result=("loss", "draw", "win")[i % 3],
                  time_class="rapid" if i % 2 else "blitz")
    for i in range(4):
        # Two hung pieces; the won run starts at ply 1, slips at the blunder.
        await add(TWO_HUNG, evals=[300, 300, 300, 300, 300, 300, -100],
                  grades={5: "inaccuracy", 7: "blunder"})
    for _ in range(3):
        # Won, no bad move after it: the slip is the first won ply.
        await add(TRADE, evals=[0, 300, 300, 300, 300, 300, 300])
    for _ in range(2):
        # A None eval breaks the run: two plies, then four from ply 4.
        await add(TRADE, evals=[300, 300, None, 300, 300, 300, 300], grades={7: "mistake"})
    # Unknown result: neither converted nor missed.
    await add(KNIGHT_TO_QUEEN, evals=won, grades={5: "miss"}, result="unknown")
    for i in range(12):
        await add(EN_PASSANT, grades={5: "blunder"}, result="win" if i % 2 else "loss")
    for i in range(8):
        # User Black, Black winning (negative White-POV evals) from ply 1.
        await add(BLACK_KNIGHT, color="black", evals=[-300, -300, -300, -300],
                  grades={4: "blunder"}, result="loss" if i % 3 else "draw")
    for _ in range(3):
        await add(TRADE, grades={7: "blunder"})
    for _ in range(2):
        # Two hung blunders in one game: one sample, one game affected.
        await add(TWO_HUNG, grades={5: "blunder", 7: "blunder"}, time_class="rapid")
    await store_facts(s, *games)
    return player, games


_WINDOWS: list[dict[str, Any]] = [
    {"since": None},
    {"since": T0 + timedelta(hours=5)},
    {"since": T0, "until": T0 + timedelta(hours=20)},
    {"since": None, "time_class": "rapid"},
    {"since": None, "time_class": "blitz"},
    {"since": T0 + timedelta(days=30)},
]


async def test_detectors_say_what_they_said_before(session: AsyncSession) -> None:
    player, _ = await _seed_player(session)
    await session.commit()
    seen = {"missed_wins": 0, "blunder_pattern": 0}
    for window in _WINDOWS:
        for with_tentative in (False, True):
            t_old: list[dict] | None = [] if with_tentative else None
            t_new: list[dict] | None = [] if with_tentative else None
            old = await _old_missed_wins(session, player.id, tentative=t_old, **window)
            new = await rec._detect_missed_wins(session, player.id, tentative=t_new, **window)
            assert new == old, window
            assert t_new == t_old, window
            seen["missed_wins"] += len(old) + len(t_old or [])

            base = await rec._player_baseline(
                session, player.id, window["since"], window.get("until"),
                window.get("time_class"),
            )
            t_old, t_new = ([], []) if with_tentative else (None, None)
            old = await _old_blunder_pattern(session, player.id, base, tentative=t_old, **window)
            new = await rec._detect_blunder_pattern(
                session, player.id, base, tentative=t_new, **window,
            )
            assert new == old, window
            assert t_new == t_old, window
            seen["blunder_pattern"] += len(old) + len(t_old or [])
    # The comparison is not vacuous: items came out of each detector.
    assert seen["missed_wins"] >= 4 and seen["blunder_pattern"] >= 4, seen


async def test_seeded_values_cover_the_awkward_paths(session: AsyncSession) -> None:
    player, games = await _seed_player(session)
    won = dict((await session.execute(
        select(WonPosition.game_id, WonPosition.slip_ply)
    )).all())
    starts = dict((await session.execute(
        select(WonPosition.game_id, WonPosition.won_from_ply)
    )).all())
    hung = dict((await session.execute(
        select(GameMove.game_id, GameMove.hung_piece_loss).where(GameMove.ply == 5)
    )).all())
    assert won[games[0].id] == 5                      # the miss
    assert won[games[6].id] == 7                      # a blunder before an inaccuracy
    assert won[games[10].id] == 2                     # no bad move: the first won ply
    assert (starts[games[13].id], won[games[13].id]) == (4, 7)  # run restarted after None
    assert won[games[15].id] == 5                     # unknown result: stored all the same
    assert games[16].id not in won                    # en passant game: never won
    assert (starts[games[28].id], won[games[28].id]) == (1, 4)  # user Black
    assert hung[games[0].id] == 320                   # knight to the queen
    assert hung[games[16].id] == -100                 # en passant: credit for the pawn
    trade = (await session.execute(
        select(GameMove.hung_piece_loss).where(GameMove.game_id == games[36].id, GameMove.ply == 7)
    )).scalar_one()
    assert trade == 10                                # bishop for knight: not hung
    two = (await session.execute(
        select(GameMove.ply, GameMove.hung_piece_loss)
        .where(GameMove.game_id == games[6].id, GameMove.hung_piece_loss.isnot(None))
    )).all()
    assert sorted(two) == [(7, 330)]                  # only blunders/misses get a value
    both = (await session.execute(
        select(GameMove.ply, GameMove.hung_piece_loss)
        .where(GameMove.game_id == games[39].id, GameMove.hung_piece_loss.isnot(None))
    )).all()
    assert sorted(both) == [(5, 320), (7, 330)]       # two hung blunders in one game
    # Opponent moves and good moves never get one.
    assert (await session.execute(
        select(func.count()).select_from(GameMove).where(
            GameMove.hung_piece_loss.isnot(None),
            GameMove.classification.notin_(("blunder", "miss")),
        )
    )).scalar_one() == 0


# --- written where the game is classified -----------------------------------------

class ScriptedOrchestrator(FakeOrchestrator):
    """Evals by position (``fen_key`` -> White-POV cp, 0 otherwise) and a
    best move nobody plays, so the grades follow the script."""

    def __init__(self, evals: dict[str, int], engine: str = "stockfish-18", **kw: Any) -> None:
        super().__init__(**kw)
        self.evals = evals
        self.engine = engine

    async def analyze_position(self, fen: str, min_depth: int | None = None, **kw: Any) -> dict[str, object]:
        result = await super().analyze_position(fen, min_depth, **kw)
        board = chess.Board(fen)
        result["engine"] = self.engine
        if not board.is_checkmate():
            best = "h2h3" if board.turn == chess.WHITE else "h7h6"
            result.update(eval_cp=self.evals.get(fen_key(board), 0), best_move_uci=best, pv=best)
        return result

    async def close(self) -> None:
        return None


def _keys(sans: list[str]) -> list[str]:
    board = chess.Board()
    out = []
    for san in sans:
        board.push_san(san)
        out.append(fen_key(board))
    return out


# +3 after plies 1-4 (a won position for White from ply 1), then 5.Ng5 drops
# to -0.5 and leaves the knight hanging.
_WON_THEN_HUNG = dict(zip(_keys(KNIGHT_TO_QUEEN), [300, 300, 300, 300, -50]))


async def _facts(gid: uuid.UUID) -> tuple[tuple[int, int] | None, list[tuple[int, int]]]:
    async with async_session() as s:
        won = (await s.execute(
            select(WonPosition.won_from_ply, WonPosition.slip_ply).where(WonPosition.game_id == gid)
        )).first()
        hung = (await s.execute(
            select(GameMove.ply, GameMove.hung_piece_loss)
            .where(GameMove.game_id == gid, GameMove.hung_piece_loss.isnot(None))
            .order_by(GameMove.ply)
        )).all()
    return (tuple(won) if won else None), [tuple(r) for r in hung]  # type: ignore[return-value]


async def _analyse(
    session: AsyncSession, orch: FakeOrchestrator, player: Any = None,
) -> tuple[uuid.UUID, uuid.UUID]:
    player = player or await make_player(session, username=f"an-{uuid.uuid4().hex[:6]}")
    game = await make_game(session, player, KNIGHT_TO_QUEEN, user_result="loss")
    job = ImportJob(player_id=player.id, status="running")
    session.add(job)
    await session.commit()
    ok = await tasks._analyze_single_game(game.id, job.id, None, orch, tasks._Stats(), JobState())
    assert ok
    return game.id, job.id


@pytest.fixture
def restore_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("inventory_depth", "deep_depth", "deep_nodes", "deep_max_positions"):
        monkeypatch.setattr(settings, key, getattr(settings, key))


async def test_analysis_stores_the_facts_and_a_reanalysis_replaces_them(
    session: AsyncSession, restore_settings: None,
) -> None:
    gid, jid = await _analyse(session, ScriptedOrchestrator(_WON_THEN_HUNG))
    async with async_session() as s:
        grade = (await s.execute(
            select(GameMove.classification).where(GameMove.game_id == gid, GameMove.ply == 5)
        )).scalar_one()
    assert grade == "miss"
    assert await _facts(gid) == ((1, 5), [(5, 320)])

    # A failed re-analysis keeps the old analysis, facts included.
    settings.inventory_depth, settings.deep_depth = 26, 27
    start = fen_key(chess.Board())
    assert not await tasks._analyze_single_game(
        gid, jid, None, ScriptedOrchestrator({}, fail_on={start}), tasks._Stats(), JobState(),
        refresh=tasks.Refresh(),
    )
    assert await _facts(gid) == ((1, 5), [(5, 320)])

    # A re-analysis that sees no won position and no blunder removes both.
    assert await tasks._analyze_single_game(
        gid, jid, None, ScriptedOrchestrator({}), tasks._Stats(), JobState(),
        refresh=tasks.Refresh(),
    )
    assert await _facts(gid) == (None, [])

    # And back.
    settings.inventory_depth, settings.deep_depth = 28, 29
    assert await tasks._analyze_single_game(
        gid, jid, None, ScriptedOrchestrator(_WON_THEN_HUNG), tasks._Stats(), JobState(),
        refresh=tasks.Refresh(),
    )
    assert await _facts(gid) == ((1, 5), [(5, 320)])


async def test_a_game_the_engine_failed_on_has_no_facts(session: AsyncSession) -> None:
    player = await make_player(session, username="failing")
    game = await make_game(session, player, KNIGHT_TO_QUEEN, user_result="loss")
    job = ImportJob(player_id=player.id, status="running")
    session.add(job)
    await session.commit()
    last = _keys(KNIGHT_TO_QUEEN)[-1]
    orch = ScriptedOrchestrator(_WON_THEN_HUNG, fail_on={last})
    assert not await tasks._analyze_single_game(
        game.id, job.id, None, orch, tasks._Stats(), JobState(),
    )
    assert await _facts(game.id) == (None, [])


async def test_reclassify_migration_rewrites_and_reset_removes_the_facts(
    session: AsyncSession,
) -> None:
    gid, _ = await _analyse(session, ScriptedOrchestrator(_WON_THEN_HUNG))
    async with async_session() as s:
        await s.execute(WonPosition.__table__.delete())
        await s.execute(update(GameMove).values(hung_piece_loss=None))
        await s.commit()
    # Step 2 re-classifies every analysed game from its stored evals.
    async with app_engine.begin() as conn:
        await migrations._step2_fix_mate_sign_and_reclassify(conn)
    assert await _facts(gid) == ((1, 5), [(5, 320)])

    async with app_engine.begin() as conn:
        await migrations._reset_games(conn, [gid])
    assert await _facts(gid) == (None, [])


async def test_removing_an_account_removes_the_facts(session: AsyncSession) -> None:
    player = await make_player(session, username="remover")
    gid, _ = await _analyse(session, ScriptedOrchestrator(_WON_THEN_HUNG), player=player)
    assert (await _facts(gid))[0] is not None
    async with async_session() as s:
        # Foreign keys are enforced: a leftover row would make this fail.
        await players_api._delete_account_games(s, player.id, "chesscom")
        await s.commit()
        assert (await s.execute(select(func.count()).select_from(WonPosition))).scalar_one() == 0
        assert (await s.execute(select(func.count()).select_from(GameMove))).scalar_one() == 0


# --- migration 22 -----------------------------------------------------------------

async def test_step22_backfills_an_older_database(session: AsyncSession) -> None:
    gid, _ = await _analyse(session, ScriptedOrchestrator(_WON_THEN_HUNG))
    player, games = await _seed_player(session)
    open_player = await make_player(session, username="open")
    open_game = await make_game(session, open_player, KNIGHT_TO_QUEEN)
    await session.commit()
    expected = {g: await _facts(g) for g in [gid, open_game.id] + [g.id for g in games]}
    assert expected[open_game.id] == (None, [])
    async with async_session() as s:
        recs_before = await rec.get_recommendations(s, player.id)

    # As before this version: no table, no column.
    async with app_engine.begin() as conn:
        await conn.execute(text("DROP TABLE won_positions"))
        await conn.execute(text("ALTER TABLE game_moves DROP COLUMN hung_piece_loss"))
        await conn.execute(text("PRAGMA user_version = 21"))
    assert await migrations.run_migrations(app_engine) == migrations.LATEST_VERSION
    assert {g: await _facts(g) for g in expected} == expected
    async with async_session() as s:
        assert await rec.get_recommendations(s, player.id) == recs_before

    # Run again: the same result.
    async with app_engine.begin() as conn:
        summary = await migrations._step22_store_won_positions_and_hung_pieces(conn)
    assert summary.startswith(f"{len(games) + 1} game(s):")
    assert {g: await _facts(g) for g in expected} == expected


@pytest.fixture
async def file_engine(tmp_path: Path) -> Any:
    eng = create_async_engine("sqlite+aiosqlite:///" + (tmp_path / "m.db").as_posix())
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield eng
    await eng.dispose()


async def test_step22_is_a_noop_on_an_empty_database(file_engine: AsyncEngine) -> None:
    async with file_engine.begin() as conn:
        assert await migrations._step22_store_won_positions_and_hung_pieces(conn) == (
            "0 game(s): 0 won position(s), 0 hung-piece value(s)"
        )
