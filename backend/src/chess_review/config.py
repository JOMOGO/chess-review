"""Application configuration via Pydantic settings."""

from pydantic_settings import BaseSettings

from chess_review.util.paths import get_db_path, get_stockfish_path
from chess_review.util.version import __version__


class Settings(BaseSettings):
    # Database
    database_url: str = ""

    # Stockfish
    stockfish_path: str = ""
    # 0 = auto: cores - 2 (leaves 2 cores free for the user; min 1)
    sf_workers: int = 0
    sf_hash_mb: int = 0  # 0 = auto-size per pool_size + available RAM
    # Threads per Stockfish engine. We default to 1 so each game gets its
    # own dedicated engine (max parallelism). Raise this only if you have
    # very few games to analyse and want each one to finish faster.
    sf_threads: int = 1
    # The defaults are the "Balanced" profile (analysis_profiles.py). A
    # database from before that profile keeps the earlier defaults (deep
    # depth 25, 2 million nodes) as saved values (migration 19).
    inventory_depth: int = 14
    deep_depth: int = 22
    # Deep pass (see analysis/deep_pass.py). A move goes to the deep pass
    # when White's winning chances (Lichess curve) change by at least this
    # many percentage points over it; 9.2 is about 100 cp near equality,
    # and a swing inside an already decided position doesn't count.
    deep_trigger_win_pct: float = 9.2
    # Node cap per deep-pass search, besides deep_depth (0 = depth only). A
    # node count gives the same result on a busy or a quiet PC, unlike a
    # time limit; at Threads=1 it is roughly 1.6 s per million nodes here.
    deep_nodes: int = 1_000_000
    # Most positions searched per game in the deep pass (0 = no cap). The
    # user's largest swings go first, see analysis/deep_pass.py.
    deep_max_positions: int = 0
    # Upper bound (seconds) on one engine search, far above what the limits
    # above normally take; a search still running then counts as a hung
    # engine: the game stays unanalyzed and the engine is replaced. A deep
    # search without a node cap (deep_nodes = 0) gets at least an hour.
    search_timeout_s: float = 300.0
    # Old deep-pass trigger in raw centipawns. The analysis uses
    # deep_trigger_win_pct now; migration 3 still reads this one.
    swing_threshold_cp: int = 100
    # Per-game cap on positions promoted to the deep pass purely because the
    # engine prefers a move the user didn't play (i.e. potential missed
    # tactics not caught by the eval-swing trigger). Bounded so this doesn't
    # explode on amateur games where played != best is the common case.
    missed_tactic_max_per_game: int = 10

    # Syzygy tablebases (path to folder with .rtbw/.rtbz files)
    syzygy_path: str = ""

    # Lichess cloud
    lichess_cloud_enabled: bool = True
    # Skip cloud lookups for positions past this ply (cloud coverage drops off
    # sharply after the opening; default is conservative so we don't miss hits).
    cloud_max_ply: int = 40

    # chess.com
    chesscom_user_agent: str = f"chess-review/{__version__}"
    # Lichess asks every client to name itself in the User-Agent (an
    # application name is enough; no contact details are sent).
    lichess_user_agent: str = f"chess-review/{__version__} (desktop game review app)"

    # Server
    host: str = "127.0.0.1"
    port: int = 18765
    dev_mode: bool = False

    model_config = {"env_prefix": "CHESS_REVIEW_", "env_file": ".env"}

    def get_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        return f"sqlite+aiosqlite:///{get_db_path()}"

    def get_stockfish_path(self) -> str:
        if self.stockfish_path:
            return self.stockfish_path
        return str(get_stockfish_path())


settings = Settings()

# Fields set through a ``CHESS_REVIEW_*`` environment variable or ``.env``.
# Captured before anything is assigned at runtime (pydantic adds assigned
# fields to ``model_fields_set``). Values saved on the Settings page never
# override these (see ``app_settings.py``).
ENV_SET_FIELDS: frozenset[str] = frozenset(settings.model_fields_set)
