"""Dependencies and parsing helpers shared by the API routers."""

import uuid
from datetime import datetime, timezone

from fastapi import Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review.db import get_session
from chess_review.models import Player

PLAYER_NOT_FOUND = "Player not found"


async def require_player(
    player_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
) -> None:
    """404 for an unknown ``player_id`` instead of an empty 200, so the
    frontend can tell "this player does not exist" from "no data yet".
    Used as a router dependency on every ``/players/{player_id}/...`` read
    endpoint; FastAPI caches ``get_session``, so the endpoint gets the same
    session."""
    found = (await session.execute(
        select(Player.id).where(Player.id == player_id)
    )).scalar_one_or_none()
    if found is None:
        raise HTTPException(status_code=404, detail=PLAYER_NOT_FOUND)


def parse_timestamp(value: str | None, name: str) -> datetime | None:
    """ISO-8601 query value as an aware datetime (UTC when no offset is
    given), ``None`` when absent. A value that can't be read is a 422, not a
    silently dropped filter."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise HTTPException(
            status_code=422,
            detail=f"'{name}' must be an ISO-8601 timestamp, e.g. 2026-01-31T00:00:00Z.",
        ) from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed
