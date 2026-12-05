"""Pydantic request/response models for the API."""

import re
import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, field_validator


class HealthResponse(BaseModel):
    status: str
    db: bool
    engine: str
    queue: bool
    # Background startup (see startup.py): starting | migrating |
    # downloading_engine | starting_engine | ready | error. Other API calls
    # answer 503 until it is "ready".
    startup: str
    startup_error: str | None = None
    # pending | downloading | starting | ready | error, with a readable
    # reason when the engine is unavailable.
    engine_state: str
    engine_error: str | None = None


class EngineRetryResponse(BaseModel):
    started: bool
    engine_state: str
    engine_error: str | None = None


# Shape only: the name becomes part of a chess.com URL, so whitespace,
# slashes and the like are refused. Deliberately lenient otherwise; whether
# the account exists is chess.com's call (checked before the player is
# created).
USERNAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,50}$")


class CreatePlayerRequest(BaseModel):
    # Only chess.com is supported; anything else is a 422.
    provider: Literal["chesscom"] = "chesscom"
    username: str
    # Create the player even though chess.com could not be reached to check
    # the name (the user chose to continue). An unknown name is still refused
    # whenever chess.com does answer.
    allow_unverified: bool = False

    @field_validator("username")
    @classmethod
    def _username_shape(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Enter a chess.com username.")
        if not USERNAME_RE.fullmatch(value):
            raise ValueError(
                "A chess.com username has only letters, digits, '_' and '-' "
                "(no spaces), and at most 50 characters."
            )
        return value


class PlayerOut(BaseModel):
    id: uuid.UUID
    provider: str
    username: str
    display_name: str | None
    created_at: datetime
    last_imported_at: datetime | None
    total_games_imported: int

    model_config = {"from_attributes": True}


class ImportStatusResponse(BaseModel):
    id: uuid.UUID
    status: str
    total_games: int
    imported_games: int
    analyzed_positions: int
    total_positions: int
    analyzed_games: int
    cache_hits: int
    cloud_hits: int
    tablebase_hits: int
    engine_hits: int
    # Deep pass: positions re-run at deep_depth, done / picked so far.
    deep_analyzed_positions: int = 0
    deep_total_positions: int = 0
    error: str | None
    started_at: datetime
    completed_at: datetime | None

    model_config = {"from_attributes": True}


class GameListItem(BaseModel):
    id: str
    white_username: str
    black_username: str
    white_rating: int | None
    black_rating: int | None
    user_color: str
    result: str
    user_result: str
    time_control: str
    time_class: str
    eco: str | None
    opening_name: str | None
    played_at: datetime
    ply_count: int
    analyzed_at: datetime | None

    model_config = {"from_attributes": True}


class GameMoveOut(BaseModel):
    ply: int
    san: str
    uci: str
    fen_before: str | None = None
    fen_after: str | None = None
    clock_remaining_ms: int | None
    eval_before_cp: int | None
    eval_after_cp: int | None
    cp_loss: int | None
    classification: str | None
    phase: str | None
    is_user_move: bool

    model_config = {"from_attributes": True}


class GameDetail(BaseModel):
    id: str
    white_username: str
    black_username: str
    white_rating: int | None
    black_rating: int | None
    user_color: str
    result: str
    user_result: str
    time_control: str
    time_class: str
    eco: str | None
    opening_name: str | None
    played_at: datetime
    ply_count: int
    pgn: str
    moves: list[GameMoveOut]

    model_config = {"from_attributes": True}


class OpeningTreeNode(BaseModel):
    fen_key: str
    san: str
    visit_count: int
    avg_cp_loss: float
    total_cp_loss: int
    children: list["OpeningTreeNode"] = []


class InsightPhasePerformance(BaseModel):
    phase: str
    color: str | None
    sample_size: int
    avg_cpl: float
    blunder_rate: float
    mistake_rate: float
    inaccuracy_rate: float


class InsightTimePressure(BaseModel):
    bucket: str
    sample_size: int
    avg_cpl: float
    blunder_rate: float
