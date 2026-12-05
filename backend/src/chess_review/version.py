"""The app's version, from one source: the backend package version.

``backend/pyproject.toml`` defines it. Every place that shows or sends a
version (FastAPI, the chess.com user agent, ``/api/health``, the Settings
page) uses ``__version__`` from here.

Where it is read:

* Running from a source checkout (dev mode, tests): ``pyproject.toml``
  itself. An editable install (``pip install -e backend``) only refreshes
  its package metadata when it is reinstalled, so after a version bump the
  metadata can lag behind the file.
* Installed or frozen (the PyInstaller ``.exe``): the package metadata via
  ``importlib.metadata``. ``chess_review.spec`` bundles it with
  ``copy_metadata``, and ``build.py`` refuses to build when the installed
  metadata doesn't match ``pyproject.toml``.
* Neither available: ``0.0.0+unknown``, so the app still starts.
"""

from __future__ import annotations

import importlib.metadata
import sys
import tomllib
from pathlib import Path

DIST_NAME = "chess-review"
UNKNOWN_VERSION = "0.0.0+unknown"

# backend/src/chess_review/version.py -> backend/pyproject.toml
_PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"


def pyproject_version(path: Path = _PYPROJECT) -> str | None:
    """``[project].version`` from a ``pyproject.toml``, or ``None``."""
    try:
        with path.open("rb") as f:
            data = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        return None
    version = data.get("project", {}).get("version")
    return version if isinstance(version, str) and version else None


def metadata_version(dist: str = DIST_NAME) -> str | None:
    """The installed package's version, or ``None`` when not installed."""
    try:
        return importlib.metadata.version(dist)
    except importlib.metadata.PackageNotFoundError:
        return None


def read_version(*, frozen: bool | None = None, pyproject: Path = _PYPROJECT) -> str:
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))
    if not frozen:
        from_file = pyproject_version(pyproject)
        if from_file:
            return from_file
    return metadata_version() or UNKNOWN_VERSION


__version__ = read_version()
