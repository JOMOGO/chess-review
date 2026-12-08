"""ORM models matching the spec's data model (Section 5)."""

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Text,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from chess_review.db import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _new_uuid() -> uuid.UUID:
    return uuid.uuid4()


class Player(Base):
    """The person whose games are analysed. Every statistic is per player.

    The games come from the player's accounts (``PlayerAccount``: at most
    one at chess.com and one at Lichess), which are the source of truth for
    importing. ``provider``/``username`` here are the player's name and
    first source, kept equal to one of its accounts (for display, file
    names and older API consumers); ``last_imported_at`` is the latest
    import watermark of any of its accounts (the player list orders on it).
    ``api/players.py`` and ``taskqueue/tasks.py`` keep them in step.
    """

    __tablename__ = "players"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_new_uuid)
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    username: Mapped[str] = mapped_column(Text, nullable=False)
    username_lower: Mapped[str] = mapped_column(Text, nullable=False)
    display_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow
    )
    last_imported_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    total_games_imported: Mapped[int] = mapped_column(Integer, default=0)

    games: Mapped[list["Game"]] = relationship(back_populates="player")
    import_jobs: Mapped[list["ImportJob"]] = relationship(back_populates="player")

    __table_args__ = (
        Index("ix_players_provider_username", "provider", "username_lower", unique=True),
    )


class PlayerAccount(Base):
    """One account of a player at a game source (chess.com or Lichess).

    An account belongs to one player, and a player has at most one account
    per source, so a player's games of one source (``Game.provider``) are
    the games of that account. ``last_imported_at`` is this account's
    import watermark (``taskqueue.tasks.import_watermark``). Created by
    migration 20 on existing databases, with one row per existing player.
    """

    __tablename__ = "player_accounts"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_new_uuid)
    player_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("players.id"), nullable=False
    )
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    username: Mapped[str] = mapped_column(Text, nullable=False)
    username_lower: Mapped[str] = mapped_column(Text, nullable=False)
    last_imported_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow
    )

    __table_args__ = (
        Index(
            "ux_player_accounts_provider_username", "provider", "username_lower", unique=True,
        ),
        Index("ux_player_accounts_player_provider", "player_id", "provider", unique=True),
    )


class Game(Base):
    __tablename__ = "games"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_new_uuid)
    player_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("players.id"), nullable=False
    )
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    provider_game_id: Mapped[str] = mapped_column(Text, nullable=False)
    pgn: Mapped[str] = mapped_column(Text, nullable=False)
    white_username: Mapped[str] = mapped_column(Text, nullable=False)
    black_username: Mapped[str] = mapped_column(Text, nullable=False)
    white_rating: Mapped[int | None] = mapped_column(Integer, nullable=True)
    black_rating: Mapped[int | None] = mapped_column(Integer, nullable=True)
    user_color: Mapped[str] = mapped_column(Text, nullable=False)
    result: Mapped[str] = mapped_column(Text, nullable=False)
    user_result: Mapped[str] = mapped_column(Text, nullable=False)
    time_control: Mapped[str] = mapped_column(Text, nullable=False)
    time_class: Mapped[str] = mapped_column(Text, nullable=False)
    eco: Mapped[str | None] = mapped_column(Text, nullable=True)
    opening_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    played_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ply_count: Mapped[int] = mapped_column(Integer, nullable=False)
    analyzed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow
    )
    # Accuracy (Lichess formula) and average capped CPL of each colour's
    # moves, written together with the move classification (shared routine
    # in analysis/game_classification.py) so the analytics don't have to load
    # every move. NULL while the game is unanalyzed, and for a colour without
    # a scored move. Added by migration 9 on existing databases.
    white_accuracy: Mapped[float | None] = mapped_column(Float, nullable=True)
    black_accuracy: Mapped[float | None] = mapped_column(Float, nullable=True)
    white_avg_cpl: Mapped[float | None] = mapped_column(Float, nullable=True)
    black_avg_cpl: Mapped[float | None] = mapped_column(Float, nullable=True)
    # How the game ended, one of ``ingestion.termination.TERMINATIONS``
    # (checkmate, resignation, timeout, ...; "unknown" when chess.com's text
    # is not recognised). Set at import; added and filled from the stored
    # PGN by migration 10 on existing databases. NULL reads as "unknown".
    termination: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The user's own note on the game and a bookmark ("star"), edited on the
    # review page (``PATCH /api/games/{id}``). Nothing else writes them: the
    # analysis, a reset by a migration and an import leave them alone. Added
    # by migration 13 on existing databases.
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_bookmarked: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0",
    )
    # What the game's current analysis was made with, written together with
    # the classification (``taskqueue/tasks.py``): the engine the evals came
    # from (``PositionEval.engine`` name, e.g. "stockfish-19"), the
    # inventory depth, the deep-pass limits (``deep_nodes`` 0 = no node
    # limit, ``deep_max_positions`` 0 = no cap) and how many critical
    # positions the deep pass wanted before its cap. The Settings page uses
    # them to find games analysed with a lower setting or an older engine
    # and to estimate how long analysis takes. NULL = not known: games
    # analysed before migration 19 get the engine and the inventory depth
    # from their stored evals, the rest stays NULL.
    analysis_engine: Mapped[str | None] = mapped_column(Text, nullable=True)
    analysis_inventory_depth: Mapped[int | None] = mapped_column(Integer, nullable=True)
    analysis_deep_depth: Mapped[int | None] = mapped_column(Integer, nullable=True)
    analysis_deep_nodes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    analysis_deep_max_positions: Mapped[int | None] = mapped_column(Integer, nullable=True)
    analysis_deep_wanted: Mapped[int | None] = mapped_column(Integer, nullable=True)

    player: Mapped["Player"] = relationship(back_populates="games")
    moves: Mapped[list["GameMove"]] = relationship(
        back_populates="game", order_by="GameMove.ply"
    )

    __table_args__ = (
        # One row per game *per player*: a game between two followed players
        # belongs to both. Replaced the global (provider, provider_game_id)
        # index in migration 15.
        Index(
            "ux_games_player_provider_id", "player_id", "provider", "provider_game_id",
            unique=True,
        ),
        # Every analytics query and the game list filter on the player and
        # usually a played_at range; the insights cache reads its fingerprint
        # (analytics/cache.py) from the second one alone. Added by migration
        # 7 on existing databases.
        Index("ix_games_player_played", "player_id", "played_at"),
        Index("ix_games_player_analyzed", "player_id", "analyzed_at"),
        # The game list's "bookmarked" filter and the dashboard's list of
        # starred games (the flag sits after ``pgn`` in the row). Added by
        # migration 13 on existing databases.
        Index("ix_games_player_bookmarked", "player_id", "is_bookmarked"),
    )


class Position(Base):
    __tablename__ = "positions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_new_uuid)
    fen_key: Mapped[str] = mapped_column(Text, nullable=False, unique=True, index=True)
    zobrist: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    material: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow
    )

    evals: Mapped[list["PositionEval"]] = relationship(back_populates="position")


class PositionEval(Base):
    __tablename__ = "position_evals"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_new_uuid)
    position_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("positions.id"), nullable=False
    )
    engine: Mapped[str] = mapped_column(Text, nullable=False)
    depth: Mapped[int] = mapped_column(Integer, nullable=False)
    eval_cp: Mapped[int | None] = mapped_column(Integer, nullable=True)
    eval_mate: Mapped[int | None] = mapped_column(Integer, nullable=True)
    best_move_uci: Mapped[str] = mapped_column(Text, nullable=False)
    pv: Mapped[str] = mapped_column(Text, nullable=False, default="")
    nodes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow
    )

    position: Mapped["Position"] = relationship(back_populates="evals")

    __table_args__ = (
        Index("ix_position_evals_pos_depth", "position_id", "depth"),
        # One row per (position, engine, depth); the analysis writes with an
        # upsert (taskqueue/tasks.py). Added by migration 8 on existing
        # databases, after removing the duplicates.
        Index(
            "ux_position_evals_pos_engine_depth", "position_id", "engine", "depth",
            unique=True,
        ),
    )


class GameMove(Base):
    __tablename__ = "game_moves"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_new_uuid)
    game_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("games.id"), nullable=False
    )
    ply: Mapped[int] = mapped_column(Integer, nullable=False)
    san: Mapped[str] = mapped_column(Text, nullable=False)
    uci: Mapped[str] = mapped_column(Text, nullable=False)
    position_before_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("positions.id"), nullable=False
    )
    position_after_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("positions.id"), nullable=False
    )
    clock_remaining_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Thinking time spent on this move (ms), from this and the mover's
    # previous clock reading plus the increment (``util.time_control.
    # move_times``). NULL for daily games and where a reading is missing.
    # Set at import; added and filled by migration 11 on existing databases.
    time_spent_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    eval_before_cp: Mapped[int | None] = mapped_column(Integer, nullable=True)
    eval_after_cp: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cp_loss: Mapped[int | None] = mapped_column(Integer, nullable=True)
    classification: Mapped[str | None] = mapped_column(Text, nullable=True)
    phase: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_user_move: Mapped[bool] = mapped_column(Boolean, nullable=False)
    # For a user move graded blunder or miss: the material (piece values of
    # analysis/motifs.py) the opponent can win net right after it, minus
    # what the move captured (``analysis/hung_piece.py::hung_piece_loss``).
    # NULL for every other move and where the position after cannot be
    # judged. Written with the classification (``classify_game_moves``);
    # the hung-piece recommendation reads it. Added and filled by migration
    # 22 on existing databases.
    hung_piece_loss: Mapped[int | None] = mapped_column(Integer, nullable=True)

    game: Mapped["Game"] = relationship(back_populates="moves")
    position_before: Mapped["Position"] = relationship(foreign_keys=[position_before_id])
    position_after: Mapped["Position"] = relationship(foreign_keys=[position_after_id])

    __table_args__ = (
        Index("ix_game_moves_game_ply", "game_id", "ply"),
        Index("ix_game_moves_classification", "game_id", "is_user_move", "classification"),
        # "Games through this position" (the game list's position filter).
        # Added by migration 7 on existing databases.
        Index("ix_game_moves_position_after", "position_after_id"),
    )


class EndgameReach(Base):
    """A point in a game where the user reached an endgame with a sustained
    winning advantage (>=+200cp for >=4 consecutive plies in the endgame
    phase). Records whether the game was actually won from there.

    At most one row per game (the *first* such entry — that's the moment
    where "conversion technique" starts mattering).
    """

    __tablename__ = "endgame_reaches"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_new_uuid)
    game_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("games.id"), nullable=False
    )
    entry_ply: Mapped[int] = mapped_column(Integer, nullable=False)
    bucket: Mapped[str] = mapped_column(Text, nullable=False)
    user_cp_at_entry: Mapped[int] = mapped_column(Integer, nullable=False)
    converted: Mapped[bool] = mapped_column(Boolean, nullable=False)
    detected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow
    )

    __table_args__ = (
        Index("ix_endgame_game", "game_id", unique=True),
        Index("ix_endgame_bucket_converted", "bucket", "converted"),
    )


class WonPosition(Base):
    """The user's first won position in an analysed game (the shared
    definition, ``analysis/winning.py``): the ply its run began and the
    user's move where it slipped (``winning.slip_ply``; meaningful for a game
    that was not won). One row per game in which the user held a won
    position, none for the others.

    Written with the classification (``analysis/game_classification.py``,
    in the transaction that sets ``analyzed_at``), removed with the game's
    analysis; the missed-wins recommendation reads it instead of every move.
    Created and filled by migration 22 on existing databases.
    """

    __tablename__ = "won_positions"

    game_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("games.id"), primary_key=True
    )
    won_from_ply: Mapped[int] = mapped_column(Integer, nullable=False)
    slip_ply: Mapped[int] = mapped_column(Integer, nullable=False)


class MoveTactic(Base):
    """A tactical motif detected on a single move.

    One row per (move, motif). A single move can have multiple motifs (e.g. a
    fork that's also a discovered attack). The detector currently writes only
    for moves classified ``mistake``/``blunder``/``miss`` — i.e. tactics the
    user *missed*. Positive cases ("you found a fork") are not yet recorded.
    """

    __tablename__ = "move_tactics"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_new_uuid)
    game_move_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("game_moves.id"), nullable=False
    )
    motif: Mapped[str] = mapped_column(Text, nullable=False)
    confidence: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    detected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow
    )

    __table_args__ = (
        Index("ix_move_tactics_move_motif", "game_move_id", "motif", unique=True),
        Index("ix_move_tactics_motif", "motif"),
    )


class PracticeAttempt(Base):
    """One finished attempt at one of the user's errors on the Practice page.

    An attempt names the game and the ply of the erroneous move, plus the
    position before that move (``fen_key``). None of these change when a
    game is re-analysed or reset by a migration: the move rows are updated
    in place, never deleted, and a position is its FEN. So an attempt keeps
    pointing at the position that was practised, whatever the analysis
    later says about it; the repetition schedule
    (``analytics/practice.py``) goes by ``fen_key``, so a position the user
    went wrong in in several games is one puzzle. Created by migration 14
    on existing databases.
    """

    __tablename__ = "practice_attempts"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_new_uuid)
    player_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("players.id"), nullable=False
    )
    game_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("games.id"), nullable=False
    )
    ply: Mapped[int] = mapped_column(Integer, nullable=False)
    fen_key: Mapped[str] = mapped_column(Text, nullable=False)
    # Solved with the first move played (no second try, hint or solution).
    correct: Mapped[bool] = mapped_column(Boolean, nullable=False)
    # Moves played on this position before it was solved or given up.
    tries: Mapped[int] = mapped_column(Integer, nullable=False)
    # Found eventually (on a later try or after the hint), without the
    # solution being shown.
    solved: Mapped[bool] = mapped_column(Boolean, nullable=False)
    hint_used: Mapped[bool] = mapped_column(Boolean, nullable=False)
    attempted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow
    )

    __table_args__ = (
        Index("ix_practice_attempts_player_fen", "player_id", "fen_key", "attempted_at"),
        Index("ix_practice_attempts_game_ply", "game_id", "ply"),
    )


class PracticeDailyItem(Base):
    """One position of a day's practice set ("Today's 10") and how it went.

    A set is the rows of one player and one local calendar day (``day``,
    ``YYYY-MM-DD`` on the PC's clock), in the order of ``position``. It is
    fixed once composed: the unique index makes a second composition of the
    same day fail instead of adding rows. ``item`` is the puzzle as it was
    served (JSON), so a set still shows its positions when a game is later
    reset for re-analysis and drops out of the practice candidates; like
    ``PracticeAttempt``, a row also names the game, ply and position. The
    rules are in ``analytics/practice_daily.py``. Created by migration 16 on
    existing databases.
    """

    __tablename__ = "practice_daily_items"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_new_uuid)
    player_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("players.id"), nullable=False
    )
    day: Mapped[str] = mapped_column(Text, nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    game_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("games.id"), nullable=False
    )
    ply: Mapped[int] = mapped_column(Integer, nullable=False)
    fen_key: Mapped[str] = mapped_column(Text, nullable=False)
    # Why it is in the set: again | review (due for repetition), focus (new,
    # from the weakest group, named in ``focus`` as "motif:fork" or
    # "phase:endgame"), new.
    source: Mapped[str] = mapped_column(Text, nullable=False)
    focus: Mapped[str | None] = mapped_column(Text, nullable=True)
    item: Mapped[str] = mapped_column(Text, nullable=False)
    # correct (first move) | solved (later) | revealed | skipped; NULL while open.
    outcome: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Moves played on it (0: given up or skipped without a move).
    tries: Mapped[int | None] = mapped_column(Integer, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow
    )

    __table_args__ = (
        Index("ux_practice_daily_player_day_pos", "player_id", "day", "position", unique=True),
    )


class PracticeDailyNoSet(Base):
    """A local day on which no daily set could be composed (nothing due, no
    new positions), as the app found when it last looked that day. Such a
    day neither counts for the streak nor breaks it. Only for a day without
    a set: once a set exists, its rows decide the day. Written by the daily
    endpoints (see ``analytics/practice_daily.py``); created by migration 17
    on existing databases.
    """

    __tablename__ = "practice_daily_no_set"

    player_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("players.id"), primary_key=True
    )
    day: Mapped[str] = mapped_column(Text, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow
    )


class RepertoireMove(Base):
    """One move of the player's opening repertoire: the move the player
    intends to play (``move_uci``, standard UCI) in a position (``fen_key``,
    the position *before* the move, with the player to move) when playing
    ``color`` ("white" or "black"). At most one per position and colour.

    User-written data that belongs to the player (the person), not to any
    game: only the repertoire endpoints (``api/repertoire.py``) write it.
    Imports, analysis, re-analysis, resets by a migration and removing an
    account leave it alone; removing the player deletes it. Created by
    migration 23 on existing databases.
    """

    __tablename__ = "repertoire_moves"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_new_uuid)
    player_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("players.id"), nullable=False
    )
    color: Mapped[str] = mapped_column(Text, nullable=False)
    fen_key: Mapped[str] = mapped_column(Text, nullable=False)
    move_uci: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    __table_args__ = (
        Index(
            "ux_repertoire_moves_player_color_fen", "player_id", "color", "fen_key",
            unique=True,
        ),
    )


class ImportJob(Base):
    __tablename__ = "import_jobs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_new_uuid)
    player_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("players.id"), nullable=False
    )
    status: Mapped[str] = mapped_column(Text, nullable=False, default="pending")
    total_games: Mapped[int] = mapped_column(Integer, default=0)
    imported_games: Mapped[int] = mapped_column(Integer, default=0)
    analyzed_positions: Mapped[int] = mapped_column(Integer, default=0)
    total_positions: Mapped[int] = mapped_column(Integer, default=0)
    analyzed_games: Mapped[int] = mapped_column(Integer, default=0)
    cache_hits: Mapped[int] = mapped_column(Integer, default=0)
    cloud_hits: Mapped[int] = mapped_column(Integer, default=0)
    tablebase_hits: Mapped[int] = mapped_column(Integer, default=0)
    engine_hits: Mapped[int] = mapped_column(Integer, default=0)
    # Deep pass (positions around big eval swings re-run at deep_depth):
    # positions done / positions picked so far. The total grows while games
    # are analysed. Added by migration 5 on existing databases.
    deep_analyzed_positions: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    deep_total_positions: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # What the job does: "import" (download + analysis), "recovery" (games
    # still without analysis, planned at startup) or "reanalysis" (games
    # that already have an analysis, re-done with the current settings or
    # engine; see ``tasks.reanalyze_with_current``). NULL on rows written
    # before migration 19 reads as an import.
    kind: Mapped[str | None] = mapped_column(Text, nullable=True)

    player: Mapped["Player"] = relationship(back_populates="import_jobs")


class AppSetting(Base):
    """One user setting saved from the Settings page, as JSON text.

    Read at startup on top of the defaults in ``config.py``; an environment
    variable (``CHESS_REVIEW_*`` or ``.env``) still wins. Created by
    migration 6 on existing databases (and by ``create_all`` on new ones).
    """

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow
    )
