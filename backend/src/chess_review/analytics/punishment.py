"""Do you punish your opponents' errors?

An *opportunity* is an opponent move graded ``mistake``, ``blunder`` or
``miss`` that you had to answer. Your reply (your very next move) decides
the outcome, in terms of its own grade (``classify_move``):

* **punished**: the reply is ``best`` or ``good``. It lost less than 40 cp
  against the engine's choice, or, in an already decided position, kept
  your winning chances within 3.7 points (``classify_move`` rule 3). You
  kept (nearly) all of what the error handed you.
* **partly**: the reply is an ``inaccuracy`` (40-99 cp): you kept most of it.
* **missed**: the reply is itself a ``mistake``, ``blunder`` or ``miss``.

Not counted: an error that ended the game (there is no reply) and a reply
that was your only legal move (no choice, so no credit or blame).

**Motifs.** The analysis stores motifs only for your own errors
(``MoveTactic``). Here the same detector (``analysis/motifs.py::
detect_motifs``) runs on the position you faced after the opponent's error,
with that position's stored best move, main line and mate score: exactly
the inputs the analysis gives it for a position where you erred, so no
engine work is needed. A motif therefore says which tactic the engine's
punishing line contains, whether or not you found it.
"""

from __future__ import annotations

import uuid
from collections import Counter
from datetime import datetime
from functools import lru_cache
from typing import Any

import chess
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from chess_review.analysis.game_classification import is_forced
from chess_review.analysis.motifs import detect_motifs
from chess_review.analytics.common import time_class_filter
from chess_review.models import Game, GameMove, Position, PositionEval

OPPONENT_ERRORS = ("mistake", "blunder", "miss")
PUNISHED = ("best", "good")
PARTLY = ("inaccuracy",)
MISSED = ("mistake", "blunder", "miss")
PHASES = ("opening", "middlegame", "endgame")
EXAMPLES = 12
_CHUNK = 500


def reply_outcome(classification: str | None) -> str | None:
    """``"punished"``, ``"partly"`` or ``"missed"`` for the grade of your
    reply to an opponent error (see the module docstring); ``None`` for an
    ungraded reply."""
    if classification in PUNISHED:
        return "punished"
    if classification in PARTLY:
        return "partly"
    if classification in MISSED:
        return "missed"
    return None


def _severity(opponent_classification: str) -> str:
    """A miss is a won position thrown away: a blunder for this purpose."""
    return "mistake" if opponent_classification == "mistake" else "blunder"


async def _best_evals(
    session: AsyncSession, position_ids: set[uuid.UUID],
) -> dict[uuid.UUID, tuple[str, str, int | None]]:
    """(best move, main line, mate score) per position from its deepest
    scored eval row, the most recent on a tie (the choice the analysis and
    the review page make)."""
    best: dict[uuid.UUID, tuple[tuple[int, Any], tuple[str, str, int | None]]] = {}
    ids = sorted(position_ids)
    for i in range(0, len(ids), _CHUNK):
        rows = (await session.execute(
            select(
                PositionEval.position_id, PositionEval.depth, PositionEval.computed_at,
                PositionEval.best_move_uci, PositionEval.pv, PositionEval.eval_mate,
            ).where(
                PositionEval.position_id.in_(ids[i:i + _CHUNK]),
                or_(PositionEval.eval_cp.isnot(None), PositionEval.eval_mate.isnot(None)),
            )
        )).all()
        for pid, depth, computed_at, best_uci, pv, mate in rows:
            rank = (depth, computed_at)
            prev = best.get(pid)
            if prev is None or rank > prev[0]:
                best[pid] = (rank, (best_uci or "", pv or "", mate))
    return {pid: v[1] for pid, v in best.items()}


@lru_cache(maxsize=65536)
def _motifs_of(fen_key: str, best_uci: str, pv: str, mate: int | None) -> tuple[str, ...]:
    """``detect_motifs`` for one position and stored line, kept across
    requests: the inputs fully determine the answer (a deeper eval brings a
    new line and so a new key)."""
    try:
        return tuple(detect_motifs(fen_key + " 0 1", best_uci, pv, mate))
    except (ValueError, IndexError, AssertionError):
        return ()


@lru_cache(maxsize=65536)
def _forced(fen_key: str) -> bool:
    return is_forced(fen_key)


def _motifs(fen_key: str, entry: tuple[str, str, int | None] | None) -> list[str]:
    if entry is None or not entry[0]:
        return []
    return list(_motifs_of(fen_key, *entry))


def _san(fen_key: str, uci: str) -> str | None:
    try:
        board = chess.Board(fen_key + " 0 1")
        move = chess.Move.from_uci(uci)
        return board.san(move) if move in board.legal_moves else None
    except (ValueError, IndexError):
        return None


def _tally() -> dict[str, int]:
    return {"opportunities": 0, "punished": 0, "partly": 0, "missed": 0}


def _row(key_name: str, key: str, t: dict[str, int]) -> dict[str, Any]:
    n = t["opportunities"]
    return {
        key_name: key, **t,
        "punished_share": round(t["punished"] / n, 4) if n else None,
    }


async def get_punishment(
    session: AsyncSession,
    player_id: uuid.UUID,
    since: datetime | None = None,
    time_class: str | None = None,
    examples: int = EXAMPLES,
    until: datetime | None = None,
    motif: str | None = None,
) -> dict[str, Any]:
    """How often you punish opponent errors, overall and per opponent-error
    severity, phase (of the position you faced) and motif.

    Returns the overall tally (``opportunities``, ``punished``, ``partly``,
    ``missed``, ``punished_share``), ``by_severity``, ``by_phase``,
    ``by_motif`` (most opportunities first), ``with_motif`` (opportunities
    with at least one motif) and ``examples``: missed opportunities, newest
    first, each at your reply (``ply``) with the opponent's move and the
    engine's punishing move; with ``motif`` only those whose punishing line
    has that motif (the tallies are unaffected).
    """
    opp = aliased(GameMove)
    reply = aliased(GameMove)
    faced = aliased(Position)
    filters = [
        Game.player_id == player_id,
        Game.analyzed_at.isnot(None),
        opp.is_user_move.is_(False),
        opp.classification.in_(OPPONENT_ERRORS),
        reply.is_user_move.is_(True),
        reply.classification.isnot(None),
    ]
    if since is not None:
        filters.append(Game.played_at >= since)
    if until is not None:
        filters.append(Game.played_at < until)
    filters += time_class_filter(time_class)
    rows = (await session.execute(
        select(
            Game.id.label("game_id"), Game.played_at, Game.opening_name, Game.user_result,
            opp.san.label("opp_san"), opp.classification.label("opp_classification"),
            opp.cp_loss.label("opp_cp_loss"),
            reply.ply, reply.san, reply.classification, reply.cp_loss, reply.phase,
            reply.position_before_id, faced.fen_key,
        )
        .select_from(opp)
        .join(Game, Game.id == opp.game_id)
        .join(reply, and_(reply.game_id == opp.game_id, reply.ply == opp.ply + 1))
        .join(faced, faced.id == reply.position_before_id)
        .where(and_(*filters))
        .order_by(Game.played_at.desc(), Game.id, reply.ply)
    )).all()

    kept = [
        r for r in rows
        if reply_outcome(r.classification) is not None and not _forced(r.fen_key)
    ]

    evals = await _best_evals(session, {r.position_before_id for r in kept})
    motif_cache: dict[uuid.UUID, list[str]] = {}

    total = _tally()
    by_severity = {k: _tally() for k in ("blunder", "mistake")}
    by_phase = {k: _tally() for k in PHASES}
    by_motif: dict[str, dict[str, int]] = {}
    with_motif = 0
    examples_out: list[dict[str, Any]] = []
    for r in kept:
        outcome = reply_outcome(r.classification)
        assert outcome is not None
        pid = r.position_before_id
        if pid not in motif_cache:
            motif_cache[pid] = _motifs(r.fen_key, evals.get(pid))
        motifs = motif_cache[pid]
        groups = [total, by_severity[_severity(r.opp_classification)]]
        if r.phase in by_phase:
            groups.append(by_phase[r.phase])
        for m in motifs:
            groups.append(by_motif.setdefault(m, _tally()))
        for t in groups:
            t["opportunities"] += 1
            t[outcome] += 1
        with_motif += bool(motifs)
        if (
            outcome == "missed" and len(examples_out) < examples
            and (motif is None or motif in motifs)
        ):
            entry = evals.get(pid)
            examples_out.append({
                "game_id": str(r.game_id),
                "ply": r.ply,
                "san": r.san,
                "classification": r.classification,
                "cp_loss": r.cp_loss,
                "phase": r.phase,
                "opening_name": r.opening_name,
                "user_result": r.user_result,
                "played_at": r.played_at.isoformat() if r.played_at else None,
                "opponent_san": r.opp_san,
                "opponent_classification": r.opp_classification,
                "opponent_cp_loss": r.opp_cp_loss,
                "best_move_san": _san(r.fen_key, entry[0]) if entry and entry[0] else None,
                "motifs": motifs,
            })

    motif_counts = Counter({m: t["opportunities"] for m, t in by_motif.items()})
    n = total["opportunities"]
    return {
        **total,
        "punished_share": round(total["punished"] / n, 4) if n else None,
        "by_severity": [_row("severity", k, t) for k, t in by_severity.items()],
        "by_phase": [_row("phase", k, t) for k, t in by_phase.items()],
        "by_motif": [
            _row("motif", m, by_motif[m])
            for m, _ in sorted(motif_counts.items(), key=lambda kv: (-kv[1], kv[0]))
        ],
        "with_motif": with_motif,
        "examples": examples_out,
    }
