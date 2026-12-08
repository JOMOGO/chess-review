"""Lichess as a game source.

From the Lichess API reference (https://lichess.org/api, "Export games of
a user", ``GET /api/games/user/{username}``): games stream newest first as
ND-JSON (one JSON object per line) with ``Accept: application/x-ndjson``;
``since``/``until`` (ms since the epoch) bound the period, ``max`` the
number of games, ``clocks=true`` puts the clock readings in the PGN as
``[%clk h:mm:ss]`` comments, ``opening=true`` adds the opening, and
``pgnInJson=true`` puts the full PGN in a ``pgn`` field; ``since``
defaults to the account's creation date. The reference describes the
export as one streamed download of all of a user's games. Anonymous
requests are streamed at 25 games per second. "Only make one request at a
time"; after a 429, "in most cases waiting one minute before retrying will
be sufficient, but some limits may require longer. Reduce your request
frequency before retrying." Every request must carry a ``User-Agent``
naming the application. ``GET /api/user/{username}`` gives the account's
``count``: ``all`` (games played on Lichess) and ``import`` (PGNs the user
uploaded to Lichess for analysis; the export does not return those).

How the import uses it (:meth:`LichessClient.iter_batches`):

* The account lookup comes first (it also tells an unknown name). When its
  ``count.all`` is 0 nothing else is asked.
* Then one range, from the start of the import (the previous import minus
  a day, or the account's creation date for a full import) up to now, read
  newest first in requests of at most ``chunk_size`` games. Each request
  is read line by line and closed before its games are handed to the
  importer (no connection is held open while games are stored, and at most
  one chunk is in memory). The next request continues below the oldest game
  received (``until``); duplicates at the boundary are dropped. An empty
  account costs one export request, N games about N / ``chunk_size``.
* Every request is retried after a network error, a 5xx or an unreadable
  line. A request that still fails ends the range there: the batch
  ``games=None`` with ``stopped_at`` (the games older than that were not
  read; the importer leaves the account's watermark where it was, so the
  next import reads the range again).
* A 429 is logged with what Lichess said (the start of its body,
  ``Retry-After``, any rate-limit headers) and pauses every request of this
  process for ``max(RATE_LIMIT_WAIT_S, Retry-After)`` plus
  ``RATE_LIMIT_MARGIN_S``, counted from the 429's arrival
  (:func:`rate_limited`). A request that gets a 429 again after that pause
  gives up with :class:`LichessRateLimitedError` (a ``SourceError``): the
  account's import stops with a note instead of grinding on.
* Spacing: an importer request (the export and the account lookup) starts
  at least ``_gap_s`` after the previous lichess.org response ended
  (``MIN_GAP_S``, doubled by every 429 up to ``MAX_GAP_S`` for the rest of
  the process: "reduce your request frequency"). The cloud evaluations do
  not wait for the gap (up to ``cloud_max_ply`` lookups per game would
  each wait a second); they stop for the job at their first 429 anyway.
* While the importer sits out a 429 pause it tells its job
  (``LichessClient.on_wait``: the moment it goes on, then ``None`` after
  the next request that got an answer), so the progress card can say so.
* One request at a time for the whole process (a lock per event loop), so
  two players' imports never ask Lichess at once. The cloud evaluations
  (``engine/lichess_cloud.py``) go to lichess.org as well and share this
  lock and the 429 pause (:func:`request_slot`, :func:`requests_paused`,
  :func:`rate_limited`).
* While an export stream runs (:meth:`LichessClient.iter_batches`, from the
  account lookup to the last request) the cloud asks nothing at all
  (:func:`export_streaming`): its positions go to the local engine instead
  of queueing behind the stream for the lock.
* An incremental import also asks once for the player's correspondence
  games of the year before the start: the export filters on the time a
  game was *created* (assumed; the reference only says "played since"), so
  a correspondence game that started before the previous import and ended
  after it would otherwise never be fetched.

Lichess can include its own engine evaluations (``evals``); they are not
requested: the app analyses every game itself.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import weakref
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Mapping
from contextlib import aclosing, asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from chess_review.config import settings
from chess_review.ingestion import source
from chess_review.ingestion.pgn_parser import (
    SKIP_ABORTED,
    SKIP_SETUP,
    SKIP_UNREADABLE,
    SKIP_VARIANT,
    GameSkipped,
    build_parsed_game,
    chesscom_style_opening_name,
    is_standard_start,
    parse_game_pgn,
    parse_pgn_datetime,
)
from chess_review.ingestion.source import GameBatch
from chess_review.ingestion.termination import termination_from_lichess

logger = logging.getLogger(__name__)

BASE_URL = "https://lichess.org"

# The earliest ``since``/``until`` the reference accepts (2013-01-01).
EARLIEST_MS = 1_356_998_400_070

# Upper bound for a server-supplied Retry-After.
_MAX_RETRY_AFTER_S = 300.0

# After a 429 no request to lichess.org starts for at least this long ("in
# most cases waiting one minute before retrying will be sufficient"), or
# for the Retry-After Lichess gives when that is longer, plus a margin so
# the next request does not arrive just as the limit lifts.
RATE_LIMIT_WAIT_S = 60.0
RATE_LIMIT_MARGIN_S = 3.0

# The least time between the end of one lichess.org response and the start
# of the next importer request, and how far 429s can stretch it.
MIN_GAP_S = 1.0
MAX_GAP_S = 10.0

# How much of a 429's body is logged.
_LOGGED_BODY_BYTES = 500

LIMITED_MESSAGE = (
    "Lichess is limiting requests from this PC right now; the games are fetched "
    "at the next import. Try again in a few minutes."
)
LIMITED_CHECK_MESSAGE = (
    "Lichess is limiting requests from this PC right now. Try again in a few minutes."
)

# Statuses of games that never became a real game (or are not finished;
# ``ongoing=false`` should keep those out anyway).
_NOT_PLAYED_STATUSES = frozenset({"aborted", "noStart", "created", "started"})

# Lichess speeds -> the app's tempos (chess.com's names, plus classical).
SPEED_TO_TIME_CLASS: dict[str, str] = {
    "ultraBullet": "bullet",
    "bullet": "bullet",
    "blitz": "blitz",
    "rapid": "rapid",
    "classical": "classical",
    "correspondence": "daily",
}


class LichessError(source.SourceError):
    """A Lichess request failed; ``str(exc)`` is readable for the user."""


class LichessPlayerNotFoundError(LichessError, source.PlayerNotFoundError):
    """Lichess has no (open) account with this username."""


class LichessRateLimitedError(LichessError):
    """Lichess answered 429 again after the pause: a lasting limit. The
    import of the account stops (the next import fetches the rest)."""


async def _sleep(seconds: float) -> None:
    """All waits of this module go through here (tests replace it)."""
    await asyncio.sleep(seconds)


def _clock() -> float:
    """The clock of the pause and the spacing (tests replace it together
    with ``_sleep``)."""
    return time.monotonic()


# One request at a time per process (per event loop: tests run each on its
# own loop), and the moment before which no request may start after a 429.
_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
    weakref.WeakKeyDictionary()
)
_pause_until = 0.0  # _clock()
# The spacing of importer requests (see the module docstring): the current
# gap, and when the last lichess.org response ended (``_clock()``; None
# before the first).
_gap_s = MIN_GAP_S
_last_end: float | None = None


def reset_request_state() -> None:
    """Forget pauses, gaps and the last response (tests)."""
    global _pause_until, _gap_s, _last_end
    _pause_until = 0.0
    _gap_s = MIN_GAP_S
    _last_end = None


def current_gap() -> float:
    """The present least time between two importer requests."""
    return _gap_s


def mark_response_end() -> None:
    """A lichess.org response has ended (read or failed): the next importer
    request keeps its distance from now."""
    global _last_end
    _last_end = _clock()


def _request_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _locks.get(loop)
    if lock is None:
        lock = _locks[loop] = asyncio.Lock()
    return lock


def request_slot() -> asyncio.Lock:
    """The process-wide "one request at a time to lichess.org" lock. Every
    request to lichess.org holds it while it runs: the importer's and the
    cloud evaluations'."""
    return _request_lock()


def requests_paused() -> bool:
    """Whether a 429 from lichess.org paused every request (for a minute)."""
    return _pause_until > _clock()


def pause_requests(seconds: float) -> None:
    """No request to lichess.org starts for ``seconds`` (after a 429)."""
    global _pause_until
    _pause_until = max(_pause_until, _clock() + seconds)


def _retry_after_value(headers: Mapping[str, str]) -> float:
    raw = headers.get("Retry-After", "")
    try:
        return min(max(float(raw), 0.0), _MAX_RETRY_AFTER_S)
    except ValueError:
        return 0.0


def rate_limited(headers: Mapping[str, str], body: bytes, what: str) -> float:
    """Lichess answered 429 to ``what`` (a short name of the request, no
    query): log what it said, pause every request of this process for
    ``max(RATE_LIMIT_WAIT_S, Retry-After) + RATE_LIMIT_MARGIN_S`` from now,
    and double the gap between importer requests (up to ``MAX_GAP_S``).
    Returns the pause in seconds."""
    global _gap_s
    wait = max(RATE_LIMIT_WAIT_S, _retry_after_value(headers)) + RATE_LIMIT_MARGIN_S
    pause_requests(wait)
    _gap_s = min(MAX_GAP_S, _gap_s * 2)
    limits = ", ".join(
        f"{name}: {value}" for name, value in headers.items()
        if name.lower().startswith(("x-ratelimit", "ratelimit"))
    )
    text = " ".join(body[:_LOGGED_BODY_BYTES].decode("utf-8", errors="replace").split())
    logger.warning(
        "Lichess answered 429 (rate limit) to %s; Retry-After: %s; %s; body: %r. "
        "Every Lichess request waits %.0fs; gap between requests now %.0fs",
        what, headers.get("Retry-After") or "none", limits or "no rate-limit headers",
        text, wait, _gap_s,
    )
    return wait


# Importer requests waiting for ``request_slot``. Cloud lookups waiting for
# the slot step aside for them (``importer_waiting``), so a user check is not
# queued behind every lookup of the games being analysed.
_importer_waiting = 0


def importer_waiting() -> bool:
    """Whether a request of the importer (or a user check) waits for the
    slot."""
    return _importer_waiting > 0


@asynccontextmanager
async def _importer_slot() -> AsyncIterator[None]:
    global _importer_waiting
    lock = _request_lock()
    _importer_waiting += 1
    try:
        await lock.acquire()
    finally:
        _importer_waiting -= 1
    try:
        yield
    finally:
        lock.release()


# Export streams running in this process (``LichessClient.iter_batches``).
# A count, not a flag: two players' imports can run at once.
_export_streams = 0


def export_streaming() -> bool:
    """Whether a Lichess export stream is running. The cloud evaluations ask
    nothing meanwhile (see the module docstring)."""
    return _export_streams > 0


def _ms(ts: datetime) -> int:
    return int(ts.timestamp() * 1000)


def _from_ms(ms: Any) -> datetime | None:
    if isinstance(ms, (int, float)) and not isinstance(ms, bool) and ms > 0:
        return datetime.fromtimestamp(ms / 1000, tz=timezone.utc)
    return None


def _count(user: dict[str, Any], key: str) -> int | None:
    """``count.<key>`` of a ``GET /api/user`` answer; None when absent."""
    counts = user.get("count")
    if isinstance(counts, dict):
        value = counts.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            return value
    return None


def _is_retryable_status(status: int) -> bool:
    return status == 429 or status >= 500


async def _read_start(resp: httpx.Response, limit: int) -> bytes:
    """Up to about ``limit`` bytes of a streamed body (what a 429 says)."""
    data = b""
    try:
        async for chunk in resp.aiter_bytes():
            data += chunk
            if len(data) >= limit:
                break
    except httpx.HTTPError:
        pass
    return data[:limit]


def _describe(exc: BaseException | None) -> str:
    if exc is None:
        return "unknown error"
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    if isinstance(exc, httpx.TimeoutException):
        return "timed out"
    if isinstance(exc, httpx.TransportError):
        return "connection failed"
    if isinstance(exc, ValueError):
        return "unreadable response"
    return type(exc).__name__


class LichessClient:
    """Lichess as a game source (``ingestion.source.GameSource``)."""

    provider = source.LICHESS

    # Waits before each retry of a failed request (timeout, connection
    # error, 5xx, unreadable line). Four attempts in total.
    retry_delays: tuple[float, ...] = (2.0, 5.0, 10.0)
    # 429s one request may get. After the first it sits out the pause
    # (:func:`rate_limited`) and tries again; another 429 after a minute's
    # silence is a lasting limit, and the request gives up
    # (:class:`LichessRateLimitedError`).
    rate_limit_attempts: int = 2
    # The username check has someone waiting on a form.
    check_retry_delays: tuple[float, ...] = (1.0,)
    check_timeout_s: float = 10.0
    # Games per export request. 200 games are about eight seconds of the
    # anonymous stream (25 games/s) and well under a megabyte of JSON in
    # memory: half the requests of 100 per chunk, while the request lock
    # (which a username check may be waiting for) is never held long, the
    # first games reach the progress card after seconds, and a stream that
    # breaks off costs one chunk's download again. A cancel does not wait
    # for the chunk: it stops the stream in flight.
    chunk_size: int = 200
    # How far before the start of an incremental import correspondence
    # games are looked for (see the module docstring).
    correspondence_lookback: timedelta = timedelta(days=365)

    def __init__(self) -> None:
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(30.0, read=60.0),
            follow_redirects=True,
            headers={"User-Agent": settings.lichess_user_agent},
        )
        # Told the moment (UTC) the importer goes on while it sits out a
        # 429 pause, and None once a request got an answer again
        # (``taskqueue.tasks`` shows it on the job's progress card).
        self.on_wait: Callable[[datetime | None], None] | None = None
        # ``count.all`` (games played on Lichess) and ``count.import``
        # (games uploaded to Lichess for analysis) of the account, from the
        # lookup at the start of ``iter_batches``; None when not given.
        self.played_games: int | None = None
        self.uploaded_games: int | None = None

    async def close(self) -> None:
        await self._client.aclose()

    # --- requests -------------------------------------------------------------------

    async def _wait_turn(self) -> None:
        """Inside the request slot: sit out a 429 pause (telling
        ``on_wait`` when it ends), then keep the gap after the previous
        response."""
        while True:
            delay = _pause_until - _clock()
            if delay <= 0:
                break
            if self.on_wait is not None:
                self.on_wait(datetime.now(timezone.utc) + timedelta(seconds=delay))
            await _sleep(delay)
        if _last_end is not None:
            gap = _last_end + _gap_s - _clock()
            if gap > 0:
                await _sleep(gap)

    def _answered(self) -> None:
        if self.on_wait is not None:
            self.on_wait(None)

    async def _send(
        self,
        url: str,
        *,
        what: str,
        params: dict[str, str] | None = None,
        ndjson: bool = False,
        retry_delays: tuple[float, ...] | None = None,
        timeout: float | None = None,
    ) -> Any:
        """GET ``url``, retrying transient failures, one request at a time
        and spaced (see the module docstring). ``what`` names the request
        in the log.

        Returns the decoded JSON, or for ``ndjson`` the list of objects of
        the streamed response (read line by line). Raises
        ``httpx.HTTPStatusError`` at once for a non-retryable status (404),
        :class:`LichessRateLimitedError` when a 429 comes again after the
        pause, and the last error once the retries are used up.
        """
        delays = self.retry_delays if retry_delays is None else retry_delays
        headers = {"Accept": "application/x-ndjson" if ndjson else "application/json"}
        last_exc: Exception | None = None
        limited = 0
        after_429 = False
        for attempt in range(len(delays) + 1):
            if attempt and not after_429:
                # (After a 429 the pause in ``_wait_turn`` is the wait.)
                delay = delays[attempt - 1]
                logger.warning(
                    "Lichess request failed (%s); retry %d/%d in %.0fs: %s",
                    _describe(last_exc), attempt, len(delays), delay, what,
                )
                await _sleep(delay)
            after_429 = False
            async with _importer_slot():
                await self._wait_turn()
                try:
                    async with self._client.stream(
                        "GET", url, params=params, headers=headers,
                        timeout=timeout if timeout is not None else httpx.USE_CLIENT_DEFAULT,
                    ) as resp:
                        if resp.status_code == 429:
                            body = await _read_start(resp, _LOGGED_BODY_BYTES)
                            rate_limited(resp.headers, body, what)
                            limited += 1
                            last_exc = httpx.HTTPStatusError(
                                "HTTP 429", request=resp.request, response=resp,
                            )
                            if limited >= self.rate_limit_attempts:
                                logger.warning(
                                    "Lichess answered 429 %d times to %s; giving up", limited, what,
                                )
                                raise LichessRateLimitedError(LIMITED_MESSAGE) from last_exc
                            after_429 = True
                            continue
                        if _is_retryable_status(resp.status_code):
                            last_exc = httpx.HTTPStatusError(
                                f"HTTP {resp.status_code}", request=resp.request, response=resp,
                            )
                            continue
                        if resp.status_code >= 400:
                            self._answered()
                            raise httpx.HTTPStatusError(
                                f"HTTP {resp.status_code}", request=resp.request, response=resp,
                            )
                        if not ndjson:
                            body = await resp.aread()
                            data = json.loads(body)
                            self._answered()
                            return data
                        items: list[Any] = []
                        async for line in resp.aiter_lines():
                            if line.strip():
                                items.append(json.loads(line))
                        self._answered()
                        return items
                except httpx.TransportError as e:  # timeouts, dropped connections
                    last_exc = e
                    continue
                except ValueError as e:  # truncated or non-JSON body / line
                    last_exc = e
                    continue
                finally:
                    mark_response_end()
        assert last_exc is not None
        raise last_exc

    async def get_user(self, username: str, *, quick: bool = False) -> dict[str, Any]:
        """Public data of a user (``GET /api/user/{username}``).

        Raises ``LichessPlayerNotFoundError`` for an unknown user (404;
        assumed, the reference documents only the 200) or a closed account
        (``disabled``), ``LichessRateLimitedError`` under a lasting rate
        limit, and ``LichessError`` when Lichess can't be reached.
        """
        url = f"{BASE_URL}/api/user/{username}"
        try:
            if quick:
                data = await self._send(
                    url, what="the account lookup",
                    retry_delays=self.check_retry_delays, timeout=self.check_timeout_s,
                )
            else:
                data = await self._send(url, what="the account lookup")
        except LichessRateLimitedError as e:
            if quick:
                raise LichessRateLimitedError(LIMITED_CHECK_MESSAGE) from e
            raise
        except httpx.HTTPStatusError as e:
            if e.response.status_code in (404, 410):
                raise LichessPlayerNotFoundError(
                    f"Lichess user '{username}' was not found. "
                    "Check the spelling of the username."
                ) from e
            raise LichessError(
                f"Could not load the account from Lichess ({_describe(e)}). Try again later."
            ) from e
        except (httpx.HTTPError, ValueError) as e:
            raise LichessError(
                f"Could not reach Lichess ({_describe(e)}). "
                "Check your internet connection and try again."
            ) from e
        if not isinstance(data, dict):
            raise LichessError("Lichess sent an unreadable answer. Try again later.")
        if data.get("disabled"):
            raise LichessPlayerNotFoundError(
                f"The Lichess account '{username}' is closed."
            )
        return data

    async def check_player(self, username: str) -> None:
        """Make sure Lichess knows ``username`` before a player is created
        (the same request the import starts with)."""
        await self.get_user(username, quick=True)

    async def fetch_games(
        self,
        username: str,
        since_ms: int,
        until_ms: int,
        *,
        perf_type: str | None = None,
    ) -> list[dict[str, Any]]:
        """One export request: at most ``chunk_size`` finished games created
        in ``[since_ms, until_ms]``, newest first. Raises
        ``LichessPlayerNotFoundError`` on a 404, ``LichessRateLimitedError``
        under a lasting rate limit and ``LichessError`` once the retries are
        used up."""
        params = {
            "since": str(since_ms),
            "until": str(until_ms),
            "max": str(self.chunk_size),
            "sort": "dateDesc",
            "moves": "true",
            "tags": "true",
            "pgnInJson": "true",
            "clocks": "true",
            "opening": "true",
            "evals": "false",
            "accuracy": "false",
            "literate": "false",
            "ongoing": "false",
            "finished": "true",
        }
        if perf_type:
            params["perfType"] = perf_type
        url = f"{BASE_URL}/api/games/user/{username}"
        try:
            items = await self._send(url, what="the games export", params=params, ndjson=True)
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                raise LichessPlayerNotFoundError(
                    f"Lichess user '{username}' was not found. "
                    "Check the spelling of the username."
                ) from e
            raise LichessError(_describe(e)) from e
        except (httpx.HTTPError, ValueError) as e:
            raise LichessError(_describe(e)) from e
        return [g for g in items if isinstance(g, dict)]

    async def _iter_range(
        self,
        username: str,
        label: str,
        since_ms: int,
        until_ms: int,
        *,
        perf_type: str | None = None,
    ) -> AsyncGenerator[GameBatch, None]:
        """The games created in ``[since_ms, until_ms]``, newest first, in
        requests of ``chunk_size``. When a request still fails after its
        retries the range ends with a ``games=None`` batch whose
        ``stopped_at`` is where it stopped (the older games were not read).
        An unknown user and a lasting rate limit raise."""
        until = until_ms
        seen: set[str] = set()
        while True:
            try:
                games = await self.fetch_games(
                    username, since_ms, until, perf_type=perf_type,
                )
            except (LichessPlayerNotFoundError, LichessRateLimitedError):
                raise
            except LichessError as e:
                stopped = _from_ms(until) or datetime.now(timezone.utc)
                logger.warning(
                    "Lichess download of %s stopped at %s UTC: %s",
                    label, f"{stopped:%Y-%m-%d %H:%M}", e,
                )
                yield GameBatch(label=label, games=None, stopped_at=stopped)
                return
            new = [g for g in games if str(g.get("id", "")) not in seen]
            seen.update(str(g.get("id", "")) for g in games)
            if new:
                yield GameBatch(label=label, games=new)
            if len(games) < self.chunk_size or not new:
                return
            created = [
                g["createdAt"] for g in games
                if isinstance(g.get("createdAt"), int) and not isinstance(g.get("createdAt"), bool)
            ]
            if not created:
                return
            # The next request continues from the oldest game received
            # (that game itself comes back if ``until`` is inclusive and
            # is dropped as a duplicate).
            until = min(created)

    async def iter_batches(
        self, username: str, since: datetime | None = None,
    ) -> AsyncGenerator[GameBatch, None]:
        """The player's finished games created since ``since`` (all games
        when ``None``), newest first, in chunks (see the module docstring).
        While this runs, :func:`export_streaming` is true."""
        global _export_streams
        _export_streams += 1
        try:
            async with aclosing(self._iter_all(username, since)) as batches:
                async for batch in batches:
                    yield batch
        finally:
            _export_streams -= 1

    async def _iter_all(
        self, username: str, since: datetime | None,
    ) -> AsyncGenerator[GameBatch, None]:
        user = await self.get_user(username)
        self.played_games = _count(user, "all")
        self.uploaded_games = _count(user, "import")
        if self.played_games == 0:
            logger.info("Lichess has no games played by %s; nothing to download", username)
            return
        now_ms = _ms(datetime.now(timezone.utc))
        created = user.get("createdAt")
        start_ms = EARLIEST_MS
        if isinstance(created, int) and not isinstance(created, bool):
            start_ms = max(start_ms, created)
        if since is not None:
            start_ms = max(start_ms, _ms(since))
        logger.info(
            "Fetching the Lichess games of %s created since %s UTC (newest first, %d per request)",
            username, f"{_from_ms(start_ms) or datetime.now(timezone.utc):%Y-%m-%d %H:%M}",
            self.chunk_size,
        )
        stopped = False
        async for batch in self._iter_range(username, "games", start_ms, now_ms):
            stopped = stopped or batch.games is None
            yield batch
        if since is not None and not stopped:
            lower = max(EARLIEST_MS, _ms(since - self.correspondence_lookback))
            if lower < start_ms:
                async for batch in self._iter_range(
                    username, "correspondence games", lower, start_ms,
                    perf_type="correspondence",
                ):
                    yield batch

    # --- one game -------------------------------------------------------------------

    def game_id(self, raw: dict[str, Any]) -> str:
        return str(raw.get("id", ""))

    def game_time(self, raw: dict[str, Any]) -> datetime | None:
        return _from_ms(raw.get("lastMoveAt")) or _from_ms(raw.get("createdAt"))

    def parse_game(self, raw: dict[str, Any], username: str) -> dict[str, Any]:
        return parse_lichess_game(raw, username)


# --- conversion of one game ----------------------------------------------------------

def lichess_time_control(raw: dict[str, Any]) -> str:
    """The game's time control in chess.com's notation (what
    ``util.time_control`` reads): ``"600"``, ``"180+2"``, ``"1/259200"`` for
    three days per move, ``"-"`` without any clock."""
    clock = raw.get("clock")
    if isinstance(clock, dict):
        initial = clock.get("initial")
        increment = clock.get("increment") or 0
        if isinstance(initial, int) and isinstance(increment, int):
            return f"{initial}" if increment == 0 else f"{initial}+{increment}"
    days = raw.get("daysPerTurn")
    if isinstance(days, int) and not isinstance(days, bool) and days > 0:
        return f"1/{days * 86400}"
    return "-"


def lichess_time_class(raw: dict[str, Any]) -> str:
    speed = raw.get("speed")
    if not isinstance(speed, str) or speed not in SPEED_TO_TIME_CLASS:
        speed = raw.get("perf")
    if isinstance(speed, str) and speed in SPEED_TO_TIME_CLASS:
        return SPEED_TO_TIME_CLASS[speed]
    return "unknown"


def _player_name(side: Any) -> str | None:
    if not isinstance(side, dict):
        return None
    user = side.get("user")
    if isinstance(user, dict):
        name = user.get("name") or user.get("id")
        if isinstance(name, str) and name:
            return name
    return None


def _display_name(side: Any, header: str) -> str:
    """The name stored for a side: the account name, else the PGN header,
    else the AI's level, else "Anonymous"."""
    name = _player_name(side)
    if name:
        return name
    if header and header != "?":
        return header
    if isinstance(side, dict) and isinstance(side.get("aiLevel"), int):
        return f"Stockfish level {side['aiLevel']}"
    return "Anonymous"


def _rating(side: Any, header: str | None) -> int | None:
    """The side's rating *after* the game, like chess.com stores it:
    Lichess gives the rating before the game plus ``ratingDiff``."""
    if isinstance(side, dict):
        rating = side.get("rating")
        if isinstance(rating, int) and not isinstance(rating, bool):
            diff = side.get("ratingDiff")
            if isinstance(diff, int) and not isinstance(diff, bool):
                return rating + diff
            return rating
    try:
        return int(header) if header else None
    except ValueError:
        return None


def parse_lichess_game(raw: dict[str, Any], target_username: str) -> dict[str, Any]:
    """One game of the Lichess export (with ``pgnInJson``) in the internal
    form. Raises ``GameSkipped`` for an aborted or unstarted game, another
    variant, a set-up starting position, a missing or unreadable PGN and a
    game without the player."""
    status = raw.get("status")
    if isinstance(status, str) and status in _NOT_PLAYED_STATUSES:
        raise GameSkipped(SKIP_ABORTED, status)
    variant = raw.get("variant", "standard")
    if variant == "fromPosition":
        raise GameSkipped(SKIP_SETUP, variant)
    if variant not in (None, "standard"):
        raise GameSkipped(SKIP_VARIANT, str(variant))
    initial_fen = raw.get("initialFen")
    if isinstance(initial_fen, str) and not is_standard_start(initial_fen):
        raise GameSkipped(SKIP_SETUP, "initialFen")
    pgn = raw.get("pgn")
    if not isinstance(pgn, str) or not pgn.strip():
        raise GameSkipped(SKIP_UNREADABLE, "no PGN")
    game_id = raw.get("id")
    if not isinstance(game_id, str) or not game_id:
        raise GameSkipped(SKIP_UNREADABLE, "no game id")

    players = raw.get("players") if isinstance(raw.get("players"), dict) else {}
    assert isinstance(players, dict)
    white_side, black_side = players.get("white"), players.get("black")
    target = target_username.lower()
    user_color: str | None = None
    if (_player_name(white_side) or "").lower() == target:
        user_color = "white"
    elif (_player_name(black_side) or "").lower() == target:
        user_color = "black"

    time_control = lichess_time_control(raw)
    walked = parse_game_pgn(
        pgn, target_username, time_control=time_control, user_color=user_color,
        clock_starts_after_first_move=True,
    )
    headers = walked["headers"]
    walked["white_username"] = _display_name(white_side, headers.get("White", ""))
    walked["black_username"] = _display_name(black_side, headers.get("Black", ""))

    opening = raw.get("opening") if isinstance(raw.get("opening"), dict) else {}
    assert isinstance(opening, dict)
    eco = opening.get("eco") or headers.get("ECO")
    opening_name = opening.get("name") or headers.get("Opening")
    if not isinstance(eco, str) or eco in ("", "?"):
        eco = None
    if not isinstance(opening_name, str) or opening_name in ("", "?"):
        opening_name = None
    # Stored in chess.com's form, so an opening played on both sites is one
    # row in the opening list, the recommendations and the filters.
    opening_name = chesscom_style_opening_name(opening_name)

    winner = raw.get("winner")
    played_at = (
        _from_ms(raw.get("lastMoveAt")) or _from_ms(raw.get("createdAt"))
        or parse_pgn_datetime(headers) or datetime.now(timezone.utc)
    )
    return build_parsed_game(
        walked,
        provider_game_id=game_id,
        pgn=pgn,
        white_rating=_rating(white_side, headers.get("WhiteElo")),
        black_rating=_rating(black_side, headers.get("BlackElo")),
        time_control=time_control,
        time_class=lichess_time_class(raw),
        termination=termination_from_lichess(
            status if isinstance(status, str) else None,
            winner if isinstance(winner, str) else None,
            walked["final_board"],
        ),
        eco=eco,
        opening_name=opening_name,
        played_at=played_at,
    )
