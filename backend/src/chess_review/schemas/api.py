"""Pydantic request/response models for the API."""

import re
import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, StrictBool, StrictInt, ValidationInfo, field_validator


class HealthResponse(BaseModel):
    status: str
    version: str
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
    # True while an older Stockfish is being replaced by the release the app
    # expects (at startup: during the downloading_engine phase).
    engine_updating: bool = False
    # Readable reason when that replacement failed and the old engine is
    # still in use; /api/engine/retry tries again.
    engine_notice: str | None = None


class EngineRetryResponse(BaseModel):
    started: bool
    engine_state: str
    engine_error: str | None = None
    engine_updating: bool = False
    engine_notice: str | None = None


# Shape only: the name becomes part of a URL at the source, so whitespace,
# slashes and the like are refused. Deliberately lenient otherwise (chess.com
# and Lichess names both fit); whether the account exists is the source's
# call (checked before the player is created).
USERNAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,50}$")

_SOURCE_NAMES = {"chesscom": "chess.com", "lichess": "Lichess"}


def _check_username(value: str, info: ValidationInfo) -> str:
    # ``provider`` is declared first, so it is validated already (absent
    # from ``info.data`` when it was refused).
    source = _SOURCE_NAMES.get(str(info.data.get("provider", "chesscom")), "chess.com")
    value = value.strip()
    if not value:
        raise ValueError(f"Enter a {source} username.")
    if not USERNAME_RE.fullmatch(value):
        raise ValueError(
            f"A {source} username has only letters, digits, '_' and '-' "
            "(no spaces), and at most 50 characters."
        )
    return value


class CreatePlayerRequest(BaseModel):
    # Where the games come from; anything else is a 422.
    provider: Literal["chesscom", "lichess"] = "chesscom"
    username: str
    # Create the player even though the source could not be reached to
    # check the name (the user chose to continue). An unknown name is still
    # refused whenever the source does answer.
    allow_unverified: bool = False

    @field_validator("username")
    @classmethod
    def _username_shape(cls, value: str, info: ValidationInfo) -> str:
        return _check_username(value, info)


class LinkAccountRequest(BaseModel):
    """``POST /api/players/{id}/accounts``: add the player's account at
    another source, so its games count together with the others."""

    provider: Literal["chesscom", "lichess"]
    username: str
    # As in ``CreatePlayerRequest``.
    allow_unverified: bool = False

    @field_validator("username")
    @classmethod
    def _username_shape(cls, value: str, info: ValidationInfo) -> str:
        return _check_username(value, info)


class AccountOut(BaseModel):
    """One account of a player at a game source."""

    id: uuid.UUID
    provider: str
    username: str
    # This account's last completed import (its watermark); None before
    # the first one.
    last_imported_at: datetime | None
    # Games stored for the player from this source.
    games: int


class PlayerOut(BaseModel):
    id: uuid.UUID
    # The player's name and first source (one of ``accounts``).
    provider: str
    username: str
    display_name: str | None
    created_at: datetime
    # The latest import of any of its accounts.
    last_imported_at: datetime | None
    total_games_imported: int
    # Oldest first; at most one per source.
    accounts: list[AccountOut] = []


class PlayerSummary(BaseModel):
    """``GET /api/players``: a player in the database, for switching
    between accounts on the import page."""

    id: uuid.UUID
    provider: str
    username: str
    last_imported_at: datetime | None
    # Games stored for the player (counted, not the stored total).
    game_count: int
    analyzed_count: int
    accounts: list[AccountOut] = []


class AccountRemovalPreview(BaseModel):
    """``GET /api/players/{id}/accounts/{account_id}/removal``: what
    removing the account would delete (all of it hangs on the games of the
    account's source), and whether it can be removed now."""

    account: AccountOut
    games: int
    analyzed_games: int
    games_with_notes: int
    bookmarked_games: int
    practice_attempts: int
    # Positions of daily practice sets ("Today's 10") from these games.
    daily_items: int
    # False for the player's last account, or while a job of the player
    # runs; ``reason`` then says why (the text of the 409).
    can_remove: bool
    reason: str | None = None


class AccountRemovalResult(AccountRemovalPreview):
    """``DELETE /api/players/{id}/accounts/{account_id}``: what was
    deleted, the player as it is now, and the safety copy made first."""

    player: PlayerOut
    # The database copy made before deleting; None for a database that is
    # not a file.
    backup_path: str | None


class PlayerRemovalPreview(BaseModel):
    """``GET /api/players/{id}/removal``: what removing the player would
    delete (everything of it), and whether it can be removed now."""

    # The player as it is (name, accounts with their games).
    player: PlayerOut
    accounts: int
    games: int
    analyzed_games: int
    games_with_notes: int
    bookmarked_games: int
    practice_attempts: int
    # Days with a daily practice set ("Today's 10") and their positions.
    daily_sets: int
    daily_items: int
    repertoire_moves: int
    # Finished import and analysis jobs (their history).
    import_jobs: int
    # False while a job of the player is pending or running; ``reason`` then
    # says why (the text of the 409).
    can_remove: bool
    reason: str | None = None


class PlayerRemovalResult(PlayerRemovalPreview):
    """``DELETE /api/players/{id}``: what was deleted (``player`` as it was)
    and the safety copy made first."""

    # The database copy made before deleting; None for a database that is
    # not a file.
    backup_path: str | None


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
    # import | recovery | reanalysis (NULL on old rows: an import).
    kind: str | None = None
    # ``error`` only informs (no problem with the job; shown without a
    # warning). From the running app's memory: False when it is not known.
    note_is_info: bool = False
    # While the import sits out a source's request to slow down: the
    # source ("Lichess") and the moment it goes on.
    waiting_source: str | None = None
    waiting_until: datetime | None = None

    model_config = {"from_attributes": True}


class CancelImportResponse(BaseModel):
    # False when the player had no unfinished job (or it ended by itself
    # just before the cancel arrived).
    cancelled: bool
    job_id: uuid.UUID | None = None


class SettingItem(BaseModel):
    value: int | bool
    default: int | bool
    # Set by an environment variable (or .env): shown, not editable.
    locked: bool
    env_var: str
    minimum: int | None = None
    maximum: int | None = None


class BenchmarkOut(BaseModel):
    """The speed of this PC (``engine/pc_benchmark.py``)."""

    engine: str
    workers: int
    hash_mb: int
    # Nodes per second of one engine while all of them search / alone.
    nps_all: int
    nps_one: int
    measured_at: datetime
    seconds: float
    # Measured with another engine, number of engines or Hash size than
    # the app runs now (a new measurement follows when it can).
    stale: bool


class EstimateOut(BaseModel):
    """How long analysis with one setting takes on this PC."""

    seconds_per_game: float
    seconds_per_100: float
    seconds_per_deep_position: float
    deep_positions_per_game: float


class ProfileOut(BaseModel):
    key: str
    label: str
    inventory_depth: int
    deep_depth: int
    deep_nodes: int
    deep_max_positions: int
    summary: str
    # None until this PC has been measured.
    estimate: EstimateOut | None = None


class WorkModelOut(BaseModel):
    positions_per_game: float
    deep_positions_per_game: float
    # "database" (the player's own analysed games) or "measurement".
    positions_source: str
    deep_source: str
    games: int


class SettingsResponse(BaseModel):
    version: str
    data_dir: str
    log_file: str
    # Folder of the database file, where the backup copies made before a
    # migration go (db_backup.py); None for a database that is not a file.
    backup_dir: str | None
    cpu_count: int
    # The worker count in use: the running pool's size, or without a running
    # engine the count it would start with (what Hash and the estimates are
    # sized for); and what "auto" (sf_workers = 0) means on this machine.
    workers_running: int
    workers_auto: int
    # Stockfish engines actually running in the pool now; 0 without an engine.
    engines_running: int = 0
    # A saved worker count that waits for the running job (or engine
    # update) to end; None when nothing waits.
    workers_pending: int | None = None
    # Why the last worker change could not be applied, if it failed.
    workers_error: str | None = None
    # Total RAM (MB, None when unknown), Hash per engine (MB) now, and
    # whether that is sized automatically (CHESS_REVIEW_SF_HASH_MB unset).
    ram_mb: int | None = None
    hash_mb: int = 0
    hash_auto: bool = True
    # Hash per engine for every possible worker count (1..cpu_count), so
    # the page can show the memory of a choice before it is saved.
    hash_by_workers: dict[int, int] = {}
    # UCI name of the running engine ("Stockfish 19"), None when none runs.
    engine_name: str | None = None
    engine_state: str = "pending"
    engine_error: str | None = None
    engine_updating: bool = False
    engine_notice: str | None = None
    benchmark: BenchmarkOut | None = None
    # idle | running | busy (a job runs) | no_engine
    benchmark_status: str = "idle"
    benchmark_message: str | None = None
    profiles: list[ProfileOut] = []
    # The profile the saved values match, or "custom".
    profile: str = "custom"
    recommended: str | None = None
    recommended_reason: str | None = None
    work_model: WorkModelOut | None = None
    settings: dict[str, SettingItem]


class SettingsUpdate(BaseModel):
    """Only the fields that change; strict types (no "14" or true-as-1)."""

    model_config = {"extra": "forbid"}

    inventory_depth: StrictInt | None = None
    deep_depth: StrictInt | None = None
    # 0 = auto.
    sf_workers: StrictInt | None = None
    lichess_cloud_enabled: StrictBool | None = None
    # 0 = depth only.
    deep_nodes: StrictInt | None = None
    # 0 = no cap.
    deep_max_positions: StrictInt | None = None


class BenchmarkStartResponse(BaseModel):
    # started | running | busy | no_engine
    status: str
    message: str | None = None


class ReanalysisEstimate(BaseModel):
    """``GET /api/players/{id}/reanalyze/estimate``."""

    mode: str
    games: int
    # Of those, games whose deep-pass settings are not known (analysed
    # before Chess Review recorded them).
    unknown_settings: int
    # Analysed games whose evals mostly come from another engine than the
    # one running now (by its PositionEval name), and that engine's name.
    other_engine_games: int
    engine_label: str | None
    inventory_searches: int
    deep_searches: int
    # None until this PC has been measured.
    seconds: float | None


class OpenPathRequest(BaseModel):
    # Only these two fixed locations can be opened; never a path from the
    # request.
    target: Literal["data_dir", "log_file"]


class OpenPathResponse(BaseModel):
    opened: str


class UpdateCheckResponse(BaseModel):
    """Result of comparing the running version against the latest GitHub release."""

    current: str
    latest: str | None
    update_available: bool
    release_url: str | None
    download_url: str | None
    # True only in the packaged app with a downloadable installer asset — i.e.
    # when POST /update/install can actually self-upgrade. In dev the UI should
    # fall back to opening download_url/release_url in the browser.
    can_self_install: bool


class UpdateInstallResponse(BaseModel):
    started: bool
    download_url: str | None
    release_url: str | None
    detail: str


class AnalyzePositionRequest(BaseModel):
    fen: str
    multipv: int = 3
    depth: int = 18


class AnalyzeLine(BaseModel):
    """One engine line for an interactively-analysed position. Evals are from
    White's perspective, matching the stored per-game evals and the eval bar."""

    rank: int
    eval_cp: int | None
    eval_mate: int | None
    best_move_uci: str | None
    best_move_san: str | None
    pv_san: list[str]
    depth: int


class AnalyzePositionResponse(BaseModel):
    fen: str
    turn: str  # "white" | "black" — side to move
    game_over: bool
    lines: list[AnalyzeLine]
    # True when an import was in flight, so the engine ran on reduced threads.
    reduced: bool = False


# The user's note on a game: plain text, at most this many characters.
GAME_NOTES_MAX_CHARS = 10_000


class GameUpdate(BaseModel):
    """``PATCH /api/games/{id}``: only the fields sent change. ``notes``
    ``null`` or blank removes the note."""

    notes: str | None = None
    is_bookmarked: StrictBool | None = None

    @field_validator("notes")
    @classmethod
    def _notes_length(cls, value: str | None) -> str | None:
        if value is not None and len(value) > GAME_NOTES_MAX_CHARS:
            raise ValueError(f"A note has at most {GAME_NOTES_MAX_CHARS:,} characters.")
        return value


class SavedFileResponse(BaseModel):
    """A file the app wrote for the user (the Downloads folder)."""

    path: str
    filename: str


class PracticeCheckRequest(BaseModel):
    """``POST /api/practice/check``: is ``move`` (UCI) a right answer in the
    position before the user's move at ``ply`` of ``game_id``?"""

    game_id: uuid.UUID
    ply: StrictInt
    move: str


class PracticeAttemptRequest(BaseModel):
    """``POST /api/players/{id}/practice/attempts``: one finished attempt."""

    game_id: uuid.UUID
    ply: StrictInt
    correct: StrictBool
    tries: StrictInt
    solved: StrictBool
    hint_used: StrictBool = False

    @field_validator("tries")
    @classmethod
    def _tries_range(cls, value: int) -> int:
        if not 0 <= value <= 20:
            raise ValueError("tries must be between 0 and 20.")
        return value


class PracticeDailyOutcomeRequest(BaseModel):
    """``PUT /api/players/{id}/practice/daily/items/{item_id}``: how one
    position of the daily set went."""

    outcome: Literal["correct", "solved", "revealed", "skipped"]
    tries: StrictInt
    hint_used: StrictBool = False

    @field_validator("tries")
    @classmethod
    def _tries_range(cls, value: int) -> int:
        if not 0 <= value <= 20:
            raise ValueError("tries must be between 0 and 20.")
        return value


class RepertoireMoveRequest(BaseModel):
    """``PUT /api/players/{id}/repertoire/moves``: the move the player
    intends to play (UCI) in a position (a ``fen_key`` or a full FEN, with
    ``color`` to move) when playing ``color``. Replaces the move stored for
    that position and colour, if any."""

    color: Literal["white", "black"]
    fen_key: str
    move_uci: str

    @field_validator("fen_key", "move_uci")
    @classmethod
    def _bounded(cls, value: str) -> str:
        if len(value) > 120:
            raise ValueError("too long.")
        return value
