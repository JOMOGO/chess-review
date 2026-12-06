"""PyInstaller-aware path resolution."""

import os
import sys
from pathlib import Path

_APP_NAME = "ChessReview"

# Points every piece of app data (database, log, engine, WebView2 profile,
# backups, update downloads) at another folder. For trial runs and
# screenshots that must not touch the real data; ordinary users never set it.
DATA_DIR_ENV = "CHESS_REVIEW_DATA_DIR"


def get_base_dir() -> Path:
    """Return the base directory of the application.

    PyInstaller bundle: directory containing the exe.
    Development: repository root.
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parents[4]


def data_dir_override() -> Path | None:
    """The folder named by ``CHESS_REVIEW_DATA_DIR`` (made absolute), or
    ``None`` when it is unset or empty."""
    raw = os.environ.get(DATA_DIR_ENV, "").strip()
    return Path(raw).expanduser().resolve() if raw else None


def get_app_data_dir() -> Path:
    """Return the persistent app data directory.

    ``%LOCALAPPDATA%/ChessReview`` (or ``~/AppData/Local/ChessReview`` if
    ``LOCALAPPDATA`` is unset). Dev mode (``uvicorn`` un-frozen) and the
    packaged ``.exe`` share the same directory by design — switching between
    them should not change which database, log, or downloaded engine you're
    looking at.

    ``CHESS_REVIEW_DATA_DIR`` replaces the whole folder: everything the app
    keeps lives there instead. Every path under the app data must be built
    from this function, so that one variable moves all of it.
    """
    override = data_dir_override()
    if override is not None:
        d = override
    else:
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        d = base / _APP_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_webview_dir() -> Path:
    """The WebView2 profile (localStorage, cache) of the app window."""
    return get_app_data_dir() / "webview"


def get_window_state_path() -> Path:
    """Size, place and maximized state of the app window (``window_state.py``)."""
    return get_app_data_dir() / "window.json"


def get_update_dir() -> Path:
    """Where the self-update downloads the installer."""
    return get_app_data_dir() / "update"


def data_location_hint() -> str:
    """Where the log file is, for messages shown in the app. The fixed text
    ``%LOCALAPPDATA%\\ChessReview`` unless ``CHESS_REVIEW_DATA_DIR`` moved
    the data elsewhere; then that folder."""
    override = data_dir_override()
    return str(override) if override is not None else "%LOCALAPPDATA%\\ChessReview"


def get_stockfish_dir() -> Path:
    """Directory where auto-downloaded Stockfish binaries live."""
    d = get_app_data_dir() / "engine"
    d.mkdir(exist_ok=True)
    return d


def _find_stockfish_in(dir_: Path) -> Path | None:
    if not dir_.exists():
        return None
    for f in dir_.iterdir():
        if f.name.startswith("stockfish") and f.suffix == ".exe":
            return f
    return None


def get_stockfish_path() -> Path:
    """Locate the Stockfish binary.

    Only looks at ``<app data>/engine/``, where the auto
    downloader keeps the Stockfish it downloaded (the app itself picks the
    engine there by the release it reports, see ``engine/sf_download.py``).
    If nothing is there yet, returns the path a binary would get.
    """
    sf_dir = get_stockfish_dir()
    found = _find_stockfish_in(sf_dir)
    if found is not None:
        return found
    return sf_dir / "stockfish.exe"


def get_log_path() -> Path:
    return get_app_data_dir() / "chess_review.log"


def get_db_path() -> Path:
    return get_app_data_dir() / "chess_review.db"


def get_static_dir() -> Path:
    """Return path to the built React frontend assets."""
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "static"  # type: ignore[attr-defined]
    return get_base_dir() / "frontend" / "dist"


def get_downloads_dir() -> Path:
    """The user's Downloads folder, where exports are saved.

    On Windows the shell's known folder (``FOLDERID_Downloads``), so a
    Downloads folder the user moved is found; otherwise, or if that call
    fails, ``~/Downloads``. Created if it does not exist. Tests replace the
    callers' reference to this function (nothing may be written to the real
    folder there).
    """
    if sys.platform == "win32":
        found = _known_downloads_folder()
        if found is not None:
            found.mkdir(parents=True, exist_ok=True)
            return found
    d = Path.home() / "Downloads"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _known_downloads_folder() -> Path | None:
    import ctypes
    import uuid
    from ctypes import wintypes

    class _Guid(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8),
        ]

    # FOLDERID_Downloads
    raw = uuid.UUID("{374DE290-123F-4565-9164-39C4925E467B}").bytes_le
    guid = _Guid.from_buffer_copy(raw)
    path_ptr = ctypes.c_wchar_p()
    try:
        shell32 = ctypes.windll.shell32
        ole32 = ctypes.windll.ole32
        result = shell32.SHGetKnownFolderPath(
            ctypes.byref(guid), 0, None, ctypes.byref(path_ptr),
        )
        try:
            if result != 0 or not path_ptr.value:
                return None
            return Path(path_ptr.value)
        finally:
            ole32.CoTaskMemFree(path_ptr)
    except (OSError, AttributeError):
        return None
