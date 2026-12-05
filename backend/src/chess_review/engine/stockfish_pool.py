"""Pool of Stockfish UCI engine instances."""

import asyncio
import logging
import os
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Coroutine

import chess
import chess.engine

from chess_review.config import settings

_POPEN_FLAGS: dict[str, object] = {}
if sys.platform == "win32":
    _POPEN_FLAGS["creationflags"] = subprocess.CREATE_NO_WINDOW

logger = logging.getLogger(__name__)

# How long an engine whose search was interrupted (job cancelled) may take
# to answer ``isready`` before it is replaced by a fresh process.
SETTLE_TIMEOUT_S = 10.0


def _detect_total_ram_mb() -> int | None:
    """Return total physical RAM in MB, or None if undetectable. Stdlib-only."""
    try:
        if sys.platform == "win32":
            import ctypes

            class _MemStatus(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = _MemStatus()
            stat.dwLength = ctypes.sizeof(_MemStatus)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))  # type: ignore[attr-defined]
            return int(stat.ullTotalPhys // (1024 * 1024))
        # POSIX (Linux/Mac)
        pages = os.sysconf("SC_PHYS_PAGES")  # type: ignore[attr-defined]
        page_size = os.sysconf("SC_PAGE_SIZE")  # type: ignore[attr-defined]
        return int(pages * page_size // (1024 * 1024))
    except Exception:
        return None


# Per-engine Hash bounds (MB) for ``auto_hash_mb``. The upper bound keeps a
# workstation from handing gigabytes to one single-threaded engine; the lower
# bound is small on purpose, so the total never exceeds the RAM share (a
# pool search is capped at a few million nodes, which a small table holds).
HASH_MIN_MB = 16
HASH_MAX_MB = 1024
# Assumed RAM when it can't be detected.
_FALLBACK_RAM_MB = 16384


def auto_hash_mb(pool_size: int, total_ram_mb: int | None = None) -> int:
    """Pick a per-engine Hash size in MB.

    Targets at most 1/4 of total RAM for Stockfish in aggregate, split over
    the ``pool_size`` pool engines plus the interactive engine (which gets
    the same Hash, see ``startup.py``). Clamped to [``HASH_MIN_MB``,
    ``HASH_MAX_MB``] per engine; the floor is low enough that the total
    stays within the quarter on any machine with at least ~64 MB of RAM per
    engine. ``total_ram_mb`` is for tests; by default the RAM is detected
    (16 GB assumed when that fails).
    """
    engines = max(1, pool_size) + 1
    total_ram = total_ram_mb if total_ram_mb is not None else _detect_total_ram_mb()
    budget = (total_ram or _FALLBACK_RAM_MB) // 4
    return max(HASH_MIN_MB, min(HASH_MAX_MB, budget // engines))


class EngineTimeoutError(RuntimeError):
    """A search did not finish within its time bound; the engine is treated
    as hung and replaced when it is released (see ``release``)."""


class StockfishPool:
    """Manages a pool of Stockfish engine processes."""

    def __init__(
        self,
        stockfish_path: str,
        pool_size: int = 2,
        hash_mb: int = 256,
        *,
        interactive_threads: int = 0,
        interactive_hash_mb: int = 0,
        interactive_busy_threads: int = 0,
    ):
        self._path = stockfish_path
        self._pool_size = pool_size
        self._hash_mb = hash_mb
        # Dedicated interactive engine config: many threads on ONE engine so a
        # single live-analysis search is as fast as possible (the opposite of
        # the pool's one-thread-per-engine, many-engines throughput config).
        # While an import runs we drop it to `busy_threads` so it coexists with
        # the import pool instead of oversubscribing every core.
        self._interactive_threads = interactive_threads if interactive_threads > 0 else (os.cpu_count() or 1)
        self._interactive_busy_threads = (
            interactive_busy_threads if interactive_busy_threads > 0
            else max(1, self._interactive_threads // 4)
        )
        self._interactive_hash_mb = interactive_hash_mb if interactive_hash_mb > 0 else hash_mb
        # Tracks the Threads value currently configured on the interactive
        # engine so we only send a setoption when it actually changes.
        self._interactive_threads_active = self._interactive_threads
        self._engines: list[chess.engine.UciProtocol] = []
        self._semaphore = asyncio.Semaphore(pool_size)
        self._available: asyncio.Queue[chess.engine.UciProtocol] = asyncio.Queue()
        self._interactive: chess.engine.UciProtocol | None = None
        self._interactive_lock = asyncio.Lock()
        self._started = False
        self._stopping = False
        # Background settle/replace tasks (see ``release``), kept so they
        # aren't garbage-collected mid-flight and ``stop`` can end them.
        self._background: set[asyncio.Task[None]] = set()
        # Engines whose search ran past its time bound (``analyse_on``): they
        # are ended and replaced when released instead of going back.
        self._hung: set[int] = set()

    @property
    def available(self) -> bool:
        return self._started and len(self._engines) > 0

    @property
    def engine_name(self) -> str:
        if self._engines:
            return self._engines[0].id.get("name", "unknown")
        return "not started"

    async def start(self) -> None:
        # ``Path("")`` is the current directory, so check for a file.
        if not self._path or not Path(self._path).is_file():
            logger.warning("Stockfish binary not found at %r", self._path)
            return

        try:
            for i in range(self._pool_size):
                engine = await self._spawn_one()
                if engine is not None:
                    self._engines.append(engine)
                    await self._available.put(engine)
                    logger.info("Started Stockfish instance %d/%d", i + 1, self._pool_size)
            if self._engines:
                # Dedicated engine for interactive single-position analysis
                # (the live /api/analyze endpoint). It is not part of the
                # pool: it never takes a pool slot, so it can't break the
                # per-game engine pinning or an interrupted engine's settle,
                # and those never wait on it. While an import runs it drops
                # to fewer threads (see ``analyse_interactive``). Started in
                # this ``try`` so a cancel here doesn't orphan the process.
                self._interactive = await self._spawn_one(
                    threads=self._interactive_threads,
                    hash_mb=self._interactive_hash_mb,
                )
        except BaseException:
            # Cancelled (app closing) or failed half-way: don't leave the
            # engines that did start running without an owner.
            await self.stop()
            raise

        self._started = True
        if self._engines:
            logger.info(
                "StockfishPool ready: %d/%d engines (%s)",
                len(self._engines), self._pool_size, self.engine_name,
            )
            if self._interactive is not None:
                logger.info(
                    "Interactive engine ready (Threads=%d, Hash=%d MB)",
                    self._interactive_threads, self._interactive_hash_mb,
                )

    async def _spawn_one(
        self,
        *,
        threads: int | None = None,
        hash_mb: int | None = None,
    ) -> chess.engine.UciProtocol | None:
        """Open one Stockfish process and configure it. Returns ``None`` on
        failure so the caller can leave that slot empty. ``threads``/``hash_mb``
        override the pool defaults (used for the interactive engine).
        """
        try:
            transport, engine = await chess.engine.popen_uci(self._path, **_POPEN_FLAGS)
            uci_options: dict[str, object] = {
                "Threads": settings.sf_threads if threads is None else threads,
                "Hash": self._hash_mb if hash_mb is None else hash_mb,
            }
            if settings.syzygy_path and Path(settings.syzygy_path).is_dir():
                uci_options["SyzygyPath"] = settings.syzygy_path
                uci_options["SyzygyProbeLimit"] = 7
            try:
                await engine.configure(uci_options)
            except BaseException:
                transport.close()  # ends the process; it isn't in the pool yet
                raise
            return engine
        except Exception:
            logger.exception("Failed to spawn Stockfish")
            return None

    @staticmethod
    def _engine_alive(engine: chess.engine.UciProtocol) -> bool:
        """True if the engine's subprocess is still running."""
        transport = getattr(engine, "transport", None)
        if transport is None:
            return False
        # asyncio transports expose is_closing(); also check returncode where
        # available for belt-and-braces.
        try:
            if transport.is_closing():
                return False
        except Exception:
            return False
        proc = getattr(transport, "_proc", None)
        if proc is not None and getattr(proc, "returncode", None) is not None:
            return False
        return True

    async def _replace_dead(self) -> None:
        """Spawn a fresh Stockfish to fill a slot a dead engine just vacated."""
        if self._stopping:
            return
        logger.warning("Replacing dead Stockfish engine")
        new_engine = await self._spawn_one()
        if self._stopping:
            # The pool was stopped while the new process started: it has no
            # owner, so end it instead of handing it out.
            if new_engine is not None:
                try:
                    await new_engine.quit()
                except Exception:
                    pass
            return
        if new_engine is None:
            logger.error(
                "Could not respawn Stockfish; pool size effectively reduced"
            )
            # Don't release the semaphore — we have one fewer real engine now.
            # Better to run at reduced capacity than hand out a poison slot.
            return
        self._engines.append(new_engine)
        self._available.put_nowait(new_engine)
        self._semaphore.release()

    def _in_background(self, coro: Coroutine[Any, Any, None]) -> None:
        task: asyncio.Task[None] = asyncio.create_task(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _settle(self, engine: chess.engine.UciProtocol) -> None:
        """Return an engine whose search was interrupted to the pool once it
        is idle again, or replace it.

        python-chess sends ``stop`` when an ``analyse`` is cancelled and only
        starts the next command after that search has ended (``bestmove``),
        so a ``ping`` (``isready``/``readyok``) that answers means the engine
        is idle and safe to hand out. No answer in time: the process is
        ended and a fresh one takes its slot.
        """
        try:
            await asyncio.wait_for(engine.ping(), timeout=SETTLE_TIMEOUT_S)
        except Exception:
            logger.warning("Interrupted Stockfish engine did not settle; replacing it")
            try:
                self._engines.remove(engine)
            except ValueError:
                pass
            await self._end_and_replace(engine)
            return
        if self._stopping:
            return
        self._available.put_nowait(engine)
        self._semaphore.release()

    async def _end_and_replace(self, engine: chess.engine.UciProtocol) -> None:
        """End an engine that can't be trusted any more (hung, or did not
        settle) and start a fresh one in its slot. The caller has already
        taken it out of ``_engines``."""
        try:
            await asyncio.wait_for(engine.quit(), timeout=2.0)
        except Exception:
            transport = getattr(engine, "transport", None)
            if transport is not None:
                transport.close()  # kills the process if it still runs
        await self._replace_dead()

    async def stop(self) -> None:
        self._stopping = True
        # Let settle/replace tasks finish rather than cancel them halfway (a
        # spawn cut off mid-way could leave a process without an owner).
        # With ``_stopping`` set they hand nothing out: a settled engine
        # stays in ``_engines`` and is quit below, a fresh one is quit at
        # once. Only a task that hangs is cancelled.
        background = list(self._background)
        if background:
            _, pending = await asyncio.wait(background, timeout=SETTLE_TIMEOUT_S + 5)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        for eng in self._engines:
            try:
                await eng.quit()
            except Exception:
                pass
        if self._interactive is not None:
            try:
                await self._interactive.quit()
            except Exception:
                pass
            self._interactive = None
        self._engines.clear()
        self._started = False
        logger.info("StockfishPool stopped")

    async def analyse(
        self,
        board: chess.Board,
        depth: int,
        *,
        game: object | None = None,
    ) -> chess.engine.InfoDict:
        """Analyse a position at the given depth. Blocks until an engine is free.

        The optional ``game`` token is passed straight through to
        ``python-chess``'s ``engine.analyse``. It only sends ``ucinewgame`` when
        the token changes between calls, so passing a stable per-game value
        keeps the transposition table warm across positions of the same game.
        """
        engine = await self.acquire()
        if engine is None:
            raise RuntimeError("Stockfish not available")
        interrupted = False
        try:
            return await engine.analyse(
                board,
                chess.engine.Limit(depth=depth),
                game=game,
            )
        except asyncio.CancelledError:
            interrupted = True
            raise
        finally:
            self.release(engine, interrupted=interrupted)

    async def analyse_interactive(
        self,
        board: chess.Board,
        depth: int,
        multipv: int,
        *,
        reduced: bool = False,
    ) -> list[chess.engine.InfoDict]:
        """Analyse a single position on the dedicated many-threaded interactive
        engine, returning up to ``multipv`` ranked lines (best first).

        This engine is NOT part of the pool and does not touch the pool
        semaphore, so it never waits on import work for an engine slot. A lock
        serializes concurrent live requests (one engine can't run two searches
        at once), and the engine is respawned if it died.

        When ``reduced`` is set (an import/reanalysis is in flight) the engine
        is reconfigured to ``interactive_busy_threads`` so a live search shares
        the CPU with the import pool instead of oversubscribing every core; it
        snaps back to full threads once the import finishes. The reconfigure is
        skipped when the thread count is already correct.
        """
        async with self._interactive_lock:
            if self._stopping or not self._started:
                # Never spawn a process for a pool that is stopped (it would
                # have no owner) or was never started (no binary).
                raise RuntimeError("Stockfish not available")
            engine = self._interactive
            if engine is None or not self._engine_alive(engine):
                engine = await self._spawn_one(
                    threads=self._interactive_threads,
                    hash_mb=self._interactive_hash_mb,
                )
                if self._stopping and engine is not None:
                    # Stopped while the new process started: end it.
                    try:
                        await engine.quit()
                    except Exception:
                        pass
                    raise RuntimeError("Stockfish not available")
                self._interactive = engine
                self._interactive_threads_active = self._interactive_threads
            if engine is None:
                raise RuntimeError("Interactive Stockfish engine unavailable")
            want = self._interactive_busy_threads if reduced else self._interactive_threads
            if want != self._interactive_threads_active:
                await engine.configure({"Threads": want})
                self._interactive_threads_active = want
            info = await engine.analyse(
                board,
                chess.engine.Limit(depth=depth),
                multipv=multipv,
            )
            return list(info) if isinstance(info, list) else [info]

    @property
    def pool_size(self) -> int:
        return self._pool_size

    async def acquire(self) -> chess.engine.UciProtocol | None:
        """Reserve one engine for an extended series of analyses (e.g., a whole
        game). Caller MUST release the engine when done. Returns None if the
        pool isn't started or no engines are available.

        Pinning an engine for a game keeps Stockfish's transposition table warm
        across the game's positions — they overlap by all-but-one move each.
        """
        if not self._started or not self._engines:
            return None
        await self._semaphore.acquire()
        try:
            engine = await self._available.get()
        except BaseException:
            self._semaphore.release()
            raise
        return engine

    def release(
        self,
        engine: chess.engine.UciProtocol | None,
        *,
        interrupted: bool = False,
    ) -> None:
        """Return a previously-acquired engine to the pool, replacing it
        with a fresh process if it died.

        ``interrupted``: the caller was cancelled, possibly in the middle of
        a search. The engine then goes back only after it has settled (see
        ``_settle``); until then its slot stays taken.

        Stockfish can crash (OOM, weird position, internal bug); without
        this check the dead process would go back in the queue and every
        subsequent ``analyse`` call against it would raise
        ``EngineTerminatedError``, silently failing entire games. Detecting
        a dead transport here and respawning in the background means one
        crash kills exactly one game's analysis, not every game queued
        behind it on that engine.
        """
        if engine is None:
            return
        if id(engine) in self._hung:
            # A search ran past its time bound: the process may still be
            # stuck in it, so it never goes back. End it and start a fresh
            # one in its slot.
            self._hung.discard(id(engine))
            try:
                self._engines.remove(engine)
            except ValueError:
                pass
            self._in_background(self._end_and_replace(engine))
            return
        if not self._engine_alive(engine):
            try:
                self._engines.remove(engine)
            except ValueError:
                pass
            # Replacement is async (popen + configure); fire-and-forget so
            # the caller's release() returns immediately. Semaphore stays
            # decremented until the new engine is ready.
            self._in_background(self._replace_dead())
            return
        if interrupted:
            self._in_background(self._settle(engine))
            return
        self._available.put_nowait(engine)
        self._semaphore.release()

    @asynccontextmanager
    async def pinned(self) -> AsyncIterator[chess.engine.UciProtocol | None]:
        """Async context manager: acquire one engine, release on exit."""
        engine = await self.acquire()
        interrupted = False
        try:
            yield engine
        except asyncio.CancelledError:
            interrupted = True
            raise
        finally:
            self.release(engine, interrupted=interrupted)

    async def analyse_on(
        self,
        engine: chess.engine.UciProtocol,
        board: chess.Board,
        depth: int,
        *,
        game: object | None = None,
        nodes: int | None = None,
        timeout: float | None = None,
    ) -> chess.engine.InfoDict:
        """Analyse on a specific engine the caller has already acquired.

        Does NOT touch the semaphore or queue — the caller is responsible for
        having held the engine via :meth:`acquire`.

        ``nodes`` caps the search (it stops at whichever of depth or nodes
        comes first). ``timeout`` is a generous upper bound in seconds: a
        search still running after it is stopped, the engine is marked as
        hung (``release`` then ends and replaces it instead of handing it
        out again) and ``EngineTimeoutError`` is raised.
        """
        limit = chess.engine.Limit(depth=depth, nodes=nodes or None)
        if timeout is None or timeout <= 0:
            return await engine.analyse(board, limit, game=game)
        try:
            return await asyncio.wait_for(engine.analyse(board, limit, game=game), timeout)
        except TimeoutError as e:
            self._hung.add(id(engine))
            logger.error(
                "Stockfish search did not finish within %.0f s (%s); the engine "
                "is treated as hung and will be replaced", timeout, board.fen(),
            )
            raise EngineTimeoutError(
                f"Stockfish search did not finish within {timeout:.0f} s"
            ) from e
