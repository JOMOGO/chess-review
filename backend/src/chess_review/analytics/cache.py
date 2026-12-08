"""In-process cache for the insights answers.

The heaviest insights (recommendations, the opening tree) take seconds on an
account with thousands of games, and the pages ask for them again on every
visit. Their result only changes when the player's games change, so the
answers are kept in memory, per player and request parameters.

Validity: every lookup first reads a small fingerprint of the player's games
(number of games, number analysed and the latest ``analyzed_at``; answered
from the ``(player_id, analyzed_at)`` index alone). An import adds games, an
analysis sets ``analyzed_at`` (to the current time), and a reset clears it;
each changes the fingerprint, so a stale answer is never served after the
data changed, whoever changed it. Games are only deleted when an account
is removed from a player or a player is removed (``api/players.py``),
which clears the whole cache.
Classifications, motifs and endgame rows only change together with
``analyzed_at``.

Answers for a sliding window (``range`` other than ``all``, or an explicit
``since``) also expire after ``RANGED_TTL_S``, since the window moves on
even when no game is added. The cache is bounded (least recently used out)
and lives only as long as the process.
"""

from __future__ import annotations

import time
import uuid
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Hashable
from typing import Any, TypeVar

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review.models import Game

T = TypeVar("T")

MAX_ENTRIES = 256
RANGED_TTL_S = 300.0


async def games_fingerprint(session: AsyncSession, player_id: uuid.UUID) -> tuple[Any, ...]:
    """A value that changes whenever a game of the player is added,
    analysed or reset."""
    row = (await session.execute(
        select(
            func.count(),
            func.count(Game.analyzed_at),
            func.max(Game.analyzed_at),
        ).where(Game.player_id == player_id)
    )).one()
    return tuple(row)


class InsightsCache:
    def __init__(self, max_entries: int = MAX_ENTRIES, ranged_ttl_s: float = RANGED_TTL_S) -> None:
        self.max_entries = max_entries
        self.ranged_ttl_s = ranged_ttl_s
        self.enabled = True
        # key -> (fingerprint, expires at (monotonic) or None, value)
        self._entries: OrderedDict[Hashable, tuple[tuple[Any, ...], float | None, Any]] = (
            OrderedDict()
        )

    def clear(self) -> None:
        self._entries.clear()

    async def get_or_compute(
        self,
        session: AsyncSession,
        player_id: uuid.UUID,
        key: Hashable,
        compute: Callable[[], Awaitable[T]],
        *,
        ranged: bool,
    ) -> T:
        """The cached answer for ``key`` of this player, or ``compute()``'s
        (then kept). ``ranged``: the answer depends on the current time."""
        if not self.enabled:
            return await compute()
        fingerprint = await games_fingerprint(session, player_id)
        full_key = (player_id, key)
        now = time.monotonic()
        hit = self._entries.get(full_key)
        if hit is not None:
            fp, expires, value = hit
            if fp == fingerprint and (expires is None or now < expires):
                self._entries.move_to_end(full_key)
                result: T = value
                return result
            del self._entries[full_key]
        value = await compute()
        expires_at = now + self.ranged_ttl_s if ranged else None
        self._entries[full_key] = (fingerprint, expires_at, value)
        while len(self._entries) > self.max_entries:
            self._entries.popitem(last=False)
        return value


insights_cache = InsightsCache()
