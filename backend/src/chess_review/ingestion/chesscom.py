"""Chess.com public API client."""

import asyncio
import logging
from collections import deque
from collections.abc import AsyncGenerator
from contextlib import aclosing
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import httpx

from chess_review.config import settings
from chess_review.ingestion import pgn_parser
from chess_review.ingestion import source
from chess_review.ingestion.source import GameBatch

logger = logging.getLogger(__name__)

BASE_URL = "https://api.chess.com/pub"

# Upper bound for a server-supplied Retry-After, so one 429 can't stall the
# import for minutes.
_MAX_RETRY_AFTER_S = 30.0

Month = tuple[int, int]  # (year, month)


class ChessComError(source.SourceError):
    """A chess.com request failed; ``str(exc)`` is readable for the user."""


class PlayerNotFoundError(ChessComError, source.PlayerNotFoundError):
    """chess.com has no (open) account with this username."""


@dataclass
class MonthGames:
    """One monthly archive. ``games`` is None when the month could not be
    downloaded after the retries."""

    label: str  # "YYYY/MM" (the URL when its month can't be read)
    games: list[dict[str, Any]] | None


@dataclass
class FetchResult:
    """Games from the selected monthly archives, newest month first."""

    games: list[dict[str, Any]] = field(default_factory=list)
    # "YYYY/MM" of months that could not be downloaded, oldest first.
    skipped_months: list[str] = field(default_factory=list)
    months_requested: int = 0


def archive_month(url: str) -> Month | None:
    """(year, month) of a monthly archive URL (``.../games/2024/05``), or
    ``None`` when the URL doesn't end that way."""
    parts = url.rstrip("/").split("/")
    if len(parts) < 2:
        return None
    try:
        year, month = int(parts[-2]), int(parts[-1])
    except ValueError:
        return None
    if not 1 <= month <= 12:
        return None
    return year, month


def select_archives(archives: list[str], since: Month | None) -> list[str]:
    """Archive URLs from month ``since`` on (inclusive); all of them when
    ``since`` is None. URLs whose month can't be read are always kept, so an
    unexpected URL format means fetching too much rather than too little."""
    if since is None:
        return list(archives)
    selected: list[str] = []
    for url in archives:
        month = archive_month(url)
        if month is None or month >= since:
            selected.append(url)
    return selected


def _month_label(url: str) -> str:
    month = archive_month(url)
    return f"{month[0]:04d}/{month[1]:02d}" if month else url


def _is_retryable_status(status: int) -> bool:
    return status == 429 or status >= 500


class ChessComClient:
    """chess.com as a game source (``ingestion.source.GameSource``): monthly
    archives, newest month first."""

    provider = source.CHESSCOM

    # Waits before each retry of a failed request (timeout, connection
    # error, 429, 5xx, unreadable body). Four attempts in total.
    retry_delays: tuple[float, ...] = (2.0, 5.0, 10.0)
    # The username check before a player is created has someone waiting on
    # a form: one quick retry and a shorter timeout per attempt.
    check_retry_delays: tuple[float, ...] = (1.0,)
    check_timeout_s: float = 10.0

    def __init__(self) -> None:
        self._client = httpx.AsyncClient(
            timeout=30.0,
            follow_redirects=True,
            headers={"User-Agent": settings.chesscom_user_agent},
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def _get_json(
        self,
        url: str,
        retry_delays: tuple[float, ...] | None = None,
        timeout: float | None = None,
    ) -> Any:
        """GET ``url`` and decode JSON, retrying transient failures.

        Raises ``httpx.HTTPStatusError`` at once for a non-retryable status
        (e.g. 404) and the last error once the retries are used up.
        ``retry_delays``/``timeout`` default to the client's own settings.
        """
        delays = self.retry_delays if retry_delays is None else retry_delays
        last_exc: Exception | None = None
        for attempt in range(len(delays) + 1):
            if attempt:
                delay = delays[attempt - 1]
                if isinstance(last_exc, httpx.HTTPStatusError):
                    delay = max(delay, _retry_after(last_exc.response))
                logger.warning(
                    "chess.com request failed (%s); retry %d/%d in %.0fs: %s",
                    _describe(last_exc), attempt, len(delays), delay, url,
                )
                await asyncio.sleep(delay)
            try:
                if timeout is None:
                    resp = await self._client.get(url)
                else:
                    resp = await self._client.get(url, timeout=timeout)
            except httpx.TransportError as e:  # timeouts, connection errors
                last_exc = e
                continue
            if _is_retryable_status(resp.status_code):
                last_exc = httpx.HTTPStatusError(
                    f"HTTP {resp.status_code}", request=resp.request, response=resp,
                )
                continue
            resp.raise_for_status()
            try:
                return resp.json()
            except ValueError as e:  # truncated / non-JSON body
                last_exc = e
                continue
        assert last_exc is not None
        raise last_exc

    async def get_archives(self, username: str, *, quick: bool = False) -> list[str]:
        """List monthly archive URLs for a player (oldest first).

        Raises ``PlayerNotFoundError`` when chess.com answers 404/410 (no such
        or a closed account) and ``ChessComError`` when chess.com can't be
        reached. ``quick`` uses the short retry/timeout of the username check.
        """
        url = f"{BASE_URL}/player/{username}/games/archives"
        try:
            if quick:
                data = await self._get_json(
                    url, retry_delays=self.check_retry_delays, timeout=self.check_timeout_s,
                )
            else:
                data = await self._get_json(url)
        except httpx.HTTPStatusError as e:
            if e.response.status_code in (404, 410):
                raise PlayerNotFoundError(
                    f"chess.com user '{username}' was not found. "
                    "Check the spelling of the username."
                ) from e
            raise ChessComError(
                f"Could not load the game archive list from chess.com ({_describe(e)}). "
                "Try again later."
            ) from e
        except (httpx.HTTPError, ValueError) as e:
            raise ChessComError(
                f"Could not reach chess.com ({_describe(e)}). "
                "Check your internet connection and try again."
            ) from e
        archives = data.get("archives", []) if isinstance(data, dict) else []
        return [a for a in archives if isinstance(a, str)]

    async def check_player(self, username: str) -> None:
        """Make sure chess.com knows ``username`` before a player is created.

        The same request and error handling as the import's first step (the
        archive list), so the check and the import agree on what an unknown
        user is: ``PlayerNotFoundError`` for an unknown or closed account,
        ``ChessComError`` when chess.com can't be reached right now.
        """
        await self.get_archives(username, quick=True)

    async def get_monthly_games(self, archive_url: str) -> list[dict[str, Any]]:
        """Download one month's games. Raises ``ChessComError`` when the
        month can't be downloaded after the retries."""
        try:
            data = await self._get_json(archive_url)
        except (httpx.HTTPError, ValueError) as e:
            raise ChessComError(
                f"could not download {_month_label(archive_url)}: {_describe(e)}"
            ) from e
        games = data.get("games", []) if isinstance(data, dict) else []
        return [g for g in games if isinstance(g, dict)]

    # Months downloaded ahead of the one being imported. The importer
    # handles one month at a time, so at most this many months (plus the
    # one in hand) of raw game JSON are in memory at once.
    month_lookahead: int = 3

    async def iter_months(
        self, username: str, since: Month | None = None,
    ) -> AsyncGenerator[MonthGames, None]:
        """Yield the games of every monthly archive from ``since`` on (all
        archives when ``since`` is None), one month at a time, newest month
        first; within a month, newest game first.

        Up to ``month_lookahead`` months are downloaded in parallel ahead of
        the one handed out, so downloading overlaps with importing while
        only a few months are held in memory. A month that still fails after
        the retries comes out with ``games=None`` (the caller reports it as
        skipped); the rest goes on. Failing to get the archive list itself
        raises ``ChessComError`` (``PlayerNotFoundError`` for an unknown
        username), since nothing can be imported then.
        """
        all_archives = await self.get_archives(username)
        archives = list(reversed(select_archives(all_archives, since)))
        if not archives:
            return
        logger.info(
            "Fetching %d of %d archives for %s (newest first)",
            len(archives), len(all_archives), username,
        )

        async def _fetch(idx: int, url: str) -> list[dict[str, Any]] | None:
            try:
                games = await self.get_monthly_games(url)
            except ChessComError as e:
                logger.warning("Skipping archive month: %s", e)
                return None
            logger.info("Archive %d/%d: %d games", idx + 1, len(archives), len(games))
            return games

        pending: deque[asyncio.Task[list[dict[str, Any]] | None]] = deque()
        next_idx = 0

        def _start_more() -> None:
            nonlocal next_idx
            while next_idx < len(archives) and len(pending) < max(1, self.month_lookahead):
                pending.append(asyncio.create_task(_fetch(next_idx, archives[next_idx])))
                next_idx += 1

        try:
            _start_more()
            for url in archives:
                games = await pending.popleft()
                _start_more()
                yield MonthGames(
                    label=_month_label(url),
                    games=None if games is None else list(reversed(games)),
                )
        finally:
            # The caller stopped early (cancelled, or an error): don't leave
            # downloads running without an owner.
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)

    async def iter_batches(
        self, username: str, since: datetime | None = None,
    ) -> AsyncGenerator[GameBatch, None]:
        """``iter_months`` from the month of ``since`` on (the source
        interface): one batch per archive month, labelled ``YYYY/MM``."""
        month = None if since is None else (since.year, since.month)
        async with aclosing(self.iter_months(username, month)) as months:
            async for m in months:
                yield GameBatch(label=m.label, games=m.games)

    def game_id(self, raw: dict[str, Any]) -> str:
        return pgn_parser.chesscom_game_id(raw)

    def game_time(self, raw: dict[str, Any]) -> datetime | None:
        return pgn_parser.chesscom_game_time(raw)

    def parse_game(self, raw: dict[str, Any], username: str) -> dict[str, Any]:
        # Looked up on the module at call time, so a test can wrap it.
        return pgn_parser.parse_chesscom_game(raw, username)

    async def get_games(self, username: str, since: Month | None = None) -> FetchResult:
        """All games of ``iter_months`` in one list (newest month first),
        with the months that could not be downloaded in ``skipped_months``.
        The importer uses ``iter_months`` directly so it never holds every
        month at once."""
        result = FetchResult()
        async for month in self.iter_months(username, since):
            result.months_requested += 1
            if month.games is None:
                result.skipped_months.append(month.label)
            else:
                result.games.extend(month.games)
        result.skipped_months.reverse()  # oldest first
        return result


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
