"""How fast Stockfish runs on this PC, measured with the app's own engines.

The measurement (``measure``) borrows every engine of the running pool for
a few seconds and runs the same node-limited searches on a fixed set of
positions: first on all engines at once (what an analysis does: one game
per engine), then on one engine alone. The result is nodes per second per
engine, as wall-clock time: nodes searched divided by the time each
``analyse`` call took, the same measure the analysis code sees. Each engine
keeps the app's Hash size and one thread.

Every search uses the same game token, so ``ucinewgame`` (which clears the
hash table, a noticeable cost with a large table) is sent once, in a short
warm-up search that is not counted.

It never runs while an import or re-analysis is going on (the caller checks,
see ``engine_control.py``): it would take the job's engines and both
results would be wrong. The result is kept in the ``app_settings`` table
under ``STORE_KEY``, with the engine name, the number of engines and the
Hash size it was measured with, so a later change of any of them shows it
as out of date.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any

import chess
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review.models import AppSetting

logger = logging.getLogger(__name__)

STORE_KEY = "pc_benchmark"

# Middlegame positions from Stockfish's own ``bench`` set: varied, legal,
# and never taken from the user's games.
BENCH_POSITIONS = (
    "4rrk1/pp1n3p/3q2pQ/2p1pb2/2PP4/2P3N1/P2B2PP/4RRK1 b - - 7 19",
    "rq3rk1/ppp2ppp/1bnpb3/3N2B1/3NP3/7P/PPPQ1PP1/2KR3R w - - 7 14",
    "r1bq1r1k/1pp1n1pp/1p1p4/4p2Q/4Pp2/1BNP4/PPP2PPP/3R1RK1 w - - 2 14",
    "r3r1k1/2p2ppp/p1p1bn2/8/1q2P3/2NPQN2/PPP3PP/R4RK1 b - - 2 15",
)
# Nodes per search: about half a second each on a typical core, so the two
# rounds take a few seconds in all.
BENCH_NODES = 300_000
WARMUP_NODES = 20_000
# Depth bound only so the node limit is what stops the search.
BENCH_DEPTH = 99
# A search that takes longer than this means the engine is stuck.
SEARCH_TIMEOUT_S = 60.0
ACQUIRE_TIMEOUT_S = 10.0


class BenchmarkError(RuntimeError):
    """The measurement could not run; the message is shown to the user."""


@dataclass(frozen=True)
class BenchmarkResult:
    engine: str           # UCI name, "Stockfish 19"
    workers: int          # engines measured at the same time
    hash_mb: int          # Hash of each engine
    nps_all: int          # nodes/s per engine with all of them searching
    nps_one: int          # nodes/s of one engine alone
    measured_at: datetime
    seconds: float        # how long the measurement took

    def to_json(self) -> str:
        data = asdict(self)
        data["measured_at"] = self.measured_at.isoformat()
        return json.dumps(data)

    @classmethod
    def from_json(cls, raw: str) -> BenchmarkResult | None:
        try:
            data = json.loads(raw)
            measured = datetime.fromisoformat(str(data["measured_at"]))
            if measured.tzinfo is None:
                measured = measured.replace(tzinfo=timezone.utc)
            result = cls(
                engine=str(data["engine"]),
                workers=int(data["workers"]),
                hash_mb=int(data["hash_mb"]),
                nps_all=int(data["nps_all"]),
                nps_one=int(data["nps_one"]),
                measured_at=measured,
                seconds=float(data["seconds"]),
            )
        except (ValueError, TypeError, KeyError):
            return None
        if result.nps_all <= 0 or result.nps_one <= 0 or result.workers <= 0:
            return None
        return result

    def matches(self, engine: str, workers: int, hash_mb: int) -> bool:
        """Measured with this engine, number of engines and Hash size."""
        return (self.engine, self.workers, self.hash_mb) == (engine, workers, hash_mb)


async def load(session: AsyncSession) -> BenchmarkResult | None:
    row = (await session.execute(
        select(AppSetting).where(AppSetting.key == STORE_KEY)
    )).scalar_one_or_none()
    if row is None:
        return None
    result = BenchmarkResult.from_json(row.value)
    if result is None:
        logger.warning("Ignoring an unreadable stored speed measurement")
    return result


async def save(session: AsyncSession, result: BenchmarkResult) -> None:
    await session.merge(AppSetting(key=STORE_KEY, value=result.to_json()))
    await session.commit()


async def _series(pool: Any, engine: Any, token: str) -> tuple[int, float]:
    """Search every benchmark position once on ``engine``: (nodes, seconds)."""
    nodes = 0
    seconds = 0.0
    for fen in BENCH_POSITIONS:
        started = time.perf_counter()
        info = await pool.analyse_on(
            engine, chess.Board(fen), BENCH_DEPTH,
            game=token, nodes=BENCH_NODES, timeout=SEARCH_TIMEOUT_S,
        )
        seconds += time.perf_counter() - started
        nodes += int(info.get("nodes") or 0)
    return nodes, seconds


def _nps(nodes: int, seconds: float) -> int:
    return int(nodes / seconds) if seconds > 0 else 0


async def measure(pool: Any) -> BenchmarkResult:
    """Run the measurement on every engine of ``pool`` (which must not be in
    use by a job). Raises ``BenchmarkError`` when it can't run."""
    count = int(getattr(pool, "engine_count", 0))
    if not getattr(pool, "available", False) or count < 1:
        raise BenchmarkError("Stockfish isn't running, so this PC can't be measured now.")
    engines: list[Any] = []
    interrupted = False
    started = time.perf_counter()
    token = f"pc-benchmark-{uuid.uuid4()}"
    try:
        for _ in range(count):
            try:
                engine = await asyncio.wait_for(pool.acquire(), ACQUIRE_TIMEOUT_S)
            except TimeoutError as e:
                raise BenchmarkError(
                    "The engines are busy; try the measurement again in a moment."
                ) from e
            if engine is None:
                raise BenchmarkError("Stockfish isn't running, so this PC can't be measured now.")
            engines.append(engine)
        first = chess.Board(BENCH_POSITIONS[0])
        await asyncio.gather(*(
            pool.analyse_on(e, first, BENCH_DEPTH, game=token, nodes=WARMUP_NODES,
                            timeout=SEARCH_TIMEOUT_S)
            for e in engines
        ))
        together = await asyncio.gather(*(_series(pool, e, token) for e in engines))
        alone = await _series(pool, engines[0], token)
    except asyncio.CancelledError:
        interrupted = True
        raise
    except BenchmarkError:
        raise
    except Exception as e:
        logger.exception("Speed measurement failed")
        raise BenchmarkError(f"The measurement failed: {e}") from e
    finally:
        for engine in engines:
            pool.release(engine, interrupted=interrupted)

    per_engine = [_nps(n, s) for n, s in together]
    result = BenchmarkResult(
        engine=str(getattr(pool, "engine_name", "unknown")),
        workers=len(engines),
        hash_mb=int(getattr(pool, "hash_mb", 0)),
        nps_all=max(1, round(sum(per_engine) / len(per_engine))),
        nps_one=max(1, _nps(*alone)),
        measured_at=datetime.now(timezone.utc),
        seconds=round(time.perf_counter() - started, 1),
    )
    logger.info(
        "Speed of this PC (%s, %d engines, Hash %d MB): %d nodes/s per engine together, "
        "%d alone (%.1f s)",
        result.engine, result.workers, result.hash_mb, result.nps_all, result.nps_one,
        result.seconds,
    )
    return result
