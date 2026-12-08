"""What the importer needs from a game source (chess.com, Lichess).

A source does three things:

* ``check_player(username)``: make sure the source knows the account
  before a player is created. Raises :class:`PlayerNotFoundError` for an
  unknown (or closed) account and :class:`SourceError` when the source
  can't be reached; ``str(exc)`` is readable for the user.
* ``iter_batches(username, since)``: the games played since ``since`` (all
  of them when ``None``), newest first, as a sequence of
  :class:`GameBatch`. Every source keeps the same promises: network errors
  are retried; a part that still fails comes out as a batch with
  ``games=None``. chess.com works per archive month: such a month is
  reported as skipped, the others are still fetched, and the account's
  import watermark is held at the start of the oldest skipped month (see
  ``taskqueue.tasks.import_watermark``). Lichess reads one range newest
  first: a request that fails ends the range, and its batch carries
  ``stopped_at`` (everything older was not read), so the account's
  watermark does not move at all. Only a few batches are in memory at
  once; the importer can stop between batches (``aclosing`` closes the
  generator, which stops any download in flight). Failing before any game
  can be listed (an unknown user, the source unreachable, a lasting rate
  limit) raises.
* ``game_id(raw)`` and ``parse_game(raw, username)``: the id of one raw
  game (to recognise stored games without parsing them) and the game in the
  importer's internal form (see ``ingestion.pgn_parser``). ``parse_game``
  raises :class:`~chess_review.ingestion.pgn_parser.GameSkipped` for a game
  the analysis can't handle.

``taskqueue.tasks`` imports each of a player's accounts
(``PlayerAccount``: at most one per source) through the source of its
``provider`` (:func:`source_for` there) and stores that provider on every
game.
"""

from __future__ import annotations

import re
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

CHESSCOM = "chesscom"
LICHESS = "lichess"
PROVIDERS: tuple[str, ...] = (CHESSCOM, LICHESS)

# How each source is named in messages for the user.
PROVIDER_NAMES: dict[str, str] = {CHESSCOM: "chess.com", LICHESS: "Lichess"}


def provider_name(provider: str) -> str:
    return PROVIDER_NAMES.get(provider, provider)


_LICHESS_ID = re.compile(r"^[A-Za-z0-9]{8}$")


def game_url(
    provider: str, provider_game_id: str, time_class: str | None, user_color: str | None,
) -> str | None:
    """The game's page at its source, or None when it can't be built.

    chess.com: ``/game/daily/<id>`` for daily games and ``/game/live/<id>``
    for the others (the id is the last part of the game's URL there; a game
    stored without a URL has its end time as id and no link). Lichess:
    ``/<id>``, from Black's side when the player had Black.
    """
    if provider == CHESSCOM:
        if not provider_game_id.isdigit():
            return None
        kind = "daily" if time_class == "daily" else "live"
        return f"https://www.chess.com/game/{kind}/{provider_game_id}"
    if provider == LICHESS:
        if not _LICHESS_ID.fullmatch(provider_game_id):
            return None
        suffix = "/black" if user_color == "black" else ""
        return f"https://lichess.org/{provider_game_id}{suffix}"
    return None


class SourceError(Exception):
    """A request to a game source failed; ``str(exc)`` is readable for the
    user."""


class PlayerNotFoundError(SourceError):
    """The source has no (open) account with this username."""


@dataclass
class GameBatch:
    """A slice of a player's games. ``label`` names the period, as
    ``"YYYY/MM"`` where the source works per month (the import watermark
    reads it); ``games`` is None when the period could not be downloaded
    after the retries. ``stopped_at`` (with ``games=None``) says the
    download stopped there: the games created before it were not read, and
    the account's watermark must not move."""

    label: str
    games: list[dict[str, Any]] | None
    stopped_at: datetime | None = None


class GameSource(Protocol):
    provider: str

    async def check_player(self, username: str) -> None: ...

    def iter_batches(
        self, username: str, since: datetime | None = None,
    ) -> AsyncGenerator[GameBatch, None]: ...

    def game_id(self, raw: dict[str, Any]) -> str: ...

    def game_time(self, raw: dict[str, Any]) -> datetime | None: ...

    def parse_game(self, raw: dict[str, Any], username: str) -> dict[str, Any]: ...

    async def close(self) -> None: ...
