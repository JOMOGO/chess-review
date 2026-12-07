"""Lichess as a game source.

From the Lichess API reference (https://lichess.org/api, "Export games of
a user", ``GET /api/games/user/{username}``): games stream newest first as
ND-JSON (one JSON object per line) with ``Accept: application/x-ndjson``;
``since``/``until`` (ms since the epoch) bound the period, ``max`` the
number of games, ``clocks=true`` puts the clock readings in the PGN as
``[%clk h:mm:ss]`` comments, ``opening=true`` adds the opening, and
``pgnInJson=true`` puts the full PGN in a ``pgn`` field. Anonymous
requests are streamed at 20 games per second. Only one request at a time;
after a 429, wait a minute before the next one. Every request must carry a
``User-Agent`` naming the application.

How the import uses it (:meth:`LichessClient.iter_batches`):

* The history is cut into calendar months, newest first, from the start of
  the import (the previous import minus a day, or the account's creation
  date for a full import) up to now. Each month is a batch labelled
  ``YYYY/MM`` like a chess.com archive month, so the import watermark and
  the "skipped months" report work the same for both sources.
* A month is read in requests of at most ``chunk_size`` games, each read
  line by line and closed before its games are handed to the importer (no
  connection is held open while games are stored, and at most one chunk is
  in memory). The next request of the month continues below the oldest
  game received (``until``); duplicates at the boundary are dropped.
* Every request is retried after a network error, a 5xx or an unreadable
  line; a 429 makes every request of this process wait
  ``rate_limit_wait_s`` (a minute) first. A month that still fails is
  reported as skipped and the import goes on with the next one.
* One request at a time for the whole process (a lock per event loop), so
  two players' imports never ask Lichess at once. The cloud evaluations
  (``engine/lichess_cloud.py``) go to lichess.org as well and share this
  lock and the 429 pause (:func:`request_slot`, :func:`requests_paused`,
  :func:`pause_requests`).
* While an export stream runs (:meth:`LichessClient.iter_batches`, from the
  account lookup to the last month) the cloud asks nothing at all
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
from collections.abc import AsyncGenerator, AsyncIterator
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


async def _sleep(seconds: float) -> None:
    """All waits of this module go through here (tests replace it)."""
    await asyncio.sleep(seconds)


# One request at a time per process (per event loop: tests run each on its
# own loop), and the moment before which no request may start after a 429.
_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
    weakref.WeakKeyDictionary()
)
_pause_until = 0.0  # time.monotonic()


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
    return _pause_until > time.monotonic()


def pause_requests(seconds: float) -> None:
    """No request to lichess.org starts for ``seconds`` (after a 429)."""
    global _pause_until
    _pause_until = max(_pause_until, time.monotonic() + seconds)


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


def _month_start(ts: datetime) -> datetime:
    return datetime(ts.year, ts.month, 1, tzinfo=timezone.utc)


def _previous_month(ts: datetime) -> datetime:
    return datetime(ts.year - 1, 12, 1, tzinfo=timezone.utc) if ts.month == 1 else (
        datetime(ts.year, ts.month - 1, 1, tzinfo=timezone.utc)
    )


def month_periods(start_ms: int, end_ms: int) -> list[tuple[str, int, int]]:
    """``(label, since_ms, until_ms)`` per calendar month (UTC) from
    ``start_ms`` to ``end_ms``, newest first; the first and last month are
    cut at the bounds. Both ends are inclusive (the reference does not say;
    a game on the boundary that comes back twice is dropped by its id)."""
    if end_ms < start_ms:
        return []
    start = _from_ms(start_ms) or datetime.fromtimestamp(0, tz=timezone.utc)
    end = _from_ms(end_ms) or start
    periods: list[tuple[str, int, int]] = []
    month = _month_start(end)
    upper = end_ms
    while True:
        lower = max(_ms(month), start_ms)
        periods.append((f"{month.year:04d}/{month.month:02d}", lower, upper))
        if _ms(month) <= start_ms:
            break
        # The previous month ends one millisecond before this one starts,
        # so a game created on the boundary is asked for once.
        upper = _ms(month) - 1
        month = _previous_month(month)
    return periods


def _is_retryable_status(status: int) -> bool:
    return status == 429 or status >= 500


def _retry_after(resp: httpx.Response) -> float:
    raw = resp.headers.get("Retry-After", "")
    try:
        return min(max(float(raw), 0.0), _MAX_RETRY_AFTER_S)
    except ValueError:
        return 0.0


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
    # After a 429 no request starts for this long ("waiting one minute
    # before retrying will be sufficient" in the reference).
    rate_limit_wait_s: float = 60.0
    # The username check has someone waiting on a form.
    check_retry_delays: tuple[float, ...] = (1.0,)
    check_timeout_s: float = 10.0
    # Games per export request: about five seconds of the anonymous stream
    # (20 games/s), so the request lock is never held for long.
    chunk_size: int = 100
    # How far before the start of an incremental import correspondence
    # games are looked for (see the module docstring).
    correspondence_lookback: timedelta = timedelta(days=365)

    def __init__(self) -> None:
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(30.0, read=60.0),
            follow_redirects=True,
            headers={"User-Agent": settings.lichess_user_agent},
        )

    async def close(self) -> None:
        await self._client.aclose()

    # --- requests -------------------------------------------------------------------

    async def _wait_for_rate_limit(self) -> None:
        delay = _pause_until - time.monotonic()
        if delay > 0:
            await _sleep(delay)

    def _rate_limited(self, resp: httpx.Response) -> float:
        wait = max(self.rate_limit_wait_s, _retry_after(resp))
        pause_requests(wait)
        logger.warning("Lichess answered 429 (rate limit); waiting %.0fs", wait)
        return wait

    async def _send(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        ndjson: bool = False,
        retry_delays: tuple[float, ...] | None = None,
        timeout: float | None = None,
    ) -> Any:
        """GET ``url``, retrying transient failures, one request at a time.

        Returns the decoded JSON, or for ``ndjson`` the list of objects of
        the streamed response (read line by line). Raises
        ``httpx.HTTPStatusError`` at once for a non-retryable status (404)
        and the last error once the retries are used up.
        """
        delays = self.retry_delays if retry_delays is None else retry_delays
        headers = {"Accept": "application/x-ndjson" if ndjson else "application/json"}
        last_exc: Exception | None = None
        for attempt in range(len(delays) + 1):
            if attempt:
                delay = delays[attempt - 1]
                logger.warning(
                    "Lichess request failed (%s); retry %d/%d in %.0fs: %s",
                    _describe(last_exc), attempt, len(delays), delay, url,
                )
                await _sleep(delay)
            async with _importer_slot():
                await self._wait_for_rate_limit()
                try:
                    async with self._client.stream(
                        "GET", url, params=params, headers=headers,
                        timeout=timeout if timeout is not None else httpx.USE_CLIENT_DEFAULT,
                    ) as resp:
                        if resp.status_code == 429:
                            self._rate_limited(resp)
                            last_exc = httpx.HTTPStatusError(
                                "HTTP 429", request=resp.request, response=resp,
                            )
                            continue
                        if _is_retryable_status(resp.status_code):
                            last_exc = httpx.HTTPStatusError(
                                f"HTTP {resp.status_code}", request=resp.request, response=resp,
                            )
                            continue
                        if resp.status_code >= 400:
                            raise httpx.HTTPStatusError(
                                f"HTTP {resp.status_code}", request=resp.request, response=resp,
                            )
                        if not ndjson:
                            body = await resp.aread()
                            return json.loads(body)
                        items: list[Any] = []
                        async for line in resp.aiter_lines():
                            if line.strip():
                                items.append(json.loads(line))
                        return items
                except httpx.TransportError as e:  # timeouts, dropped connections
                    last_exc = e
                    continue
                except ValueError as e:  # truncated or non-JSON body / line
                    last_exc = e
                    continue
        assert last_exc is not None
        raise last_exc

    async def get_user(self, username: str, *, quick: bool = False) -> dict[str, Any]:
        """Public data of a user (``GET /api/user/{username}``).

        Raises ``LichessPlayerNotFoundError`` for an unknown user (404;
        assumed, the reference documents only the 200) or a closed account
        (``disabled``), and ``LichessError`` when Lichess can't be reached.
        """
        url = f"{BASE_URL}/api/user/{username}"
        try:
            if quick:
                data = await self._send(
                    url, retry_delays=self.check_retry_delays, timeout=self.check_timeout_s,
                )
            else:
                data = await self._send(url)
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
        ``LichessPlayerNotFoundError`` on a 404 and ``LichessError`` once
        the retries are used up."""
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
            items = await self._send(url, params=params, ndjson=True)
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

    async def _iter_period(
        self,
        username: str,
        label: str,
        since_ms: int,
        until_ms: int,
        *,
        perf_type: str | None = None,
    ) -> AsyncGenerator[GameBatch, None]:
        """The games of one period in chunks of ``chunk_size``; a final
        ``games=None`` batch when the period could not be read in full."""
        until = until_ms
        seen: set[str] = set()
        while True:
            try:
                games = await self.fetch_games(
                    username, since_ms, until, perf_type=perf_type,
                )
            except LichessPlayerNotFoundError:
                raise
            except LichessError as e:
                logger.warning("Skipping Lichess period %s: %s", label, e)
                yield GameBatch(label=label, games=None)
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
        when ``None``), newest first, one calendar month at a time (see the
        module docstring). While this runs, :func:`export_streaming` is
        true."""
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
        now_ms = _ms(datetime.now(timezone.utc))
        created = user.get("createdAt")
        start_ms = EARLIEST_MS
        if isinstance(created, int) and not isinstance(created, bool):
            start_ms = max(start_ms, created)
        if since is not None:
            start_ms = max(start_ms, _ms(since))
        periods = month_periods(start_ms, now_ms)
        logger.info(
            "Fetching %d Lichess month(s) for %s (newest first)", len(periods), username,
        )
        for label, lower, upper in periods:
            async for batch in self._iter_period(username, label, lower, upper):
                yield batch
        if since is not None:
            lower = max(EARLIEST_MS, _ms(since - self.correspondence_lookback))
            if lower < start_ms:
                async for batch in self._iter_period(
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
