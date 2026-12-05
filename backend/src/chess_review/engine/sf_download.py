"""Download Stockfish on first run, and replace an older release later.

The app expects one Stockfish release (``SF_RELEASE_TAG``). Since
Stockfish 19 there is one Windows x86-64 build for every processor: the
"universal" binary picks the fastest code for the CPU it runs on, so there
is nothing to detect here.

Which release is installed is read from the engine itself (its UCI
``id name``, "Stockfish 19"), not from the file name, so a renamed or
hand-placed exe in the engine folder is recognised too.

On start (``ensure_stockfish``):

* the engine folder holds the expected release: use it (and remove any
  other Stockfish exe still lying there, e.g. an old one that could not be
  deleted while it ran);
* it holds another, working Stockfish (after an app update, Stockfish 18):
  download the expected release, check it, and switch to it only once it
  works; the old one is then removed. When that fails (offline, blocked,
  damaged download) the old engine stays in use and the reason is returned,
  so the app can say so and try again later;
* it holds nothing usable: download (first run).

A binary set with ``CHESS_REVIEW_STOCKFISH_PATH`` is never looked at here
(see ``startup.py``).
"""

import hashlib
import io
import logging
import os
import shutil
import subprocess
import sys
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import httpx

from chess_review.util.paths import get_stockfish_dir
from chess_review.util.threads import run_in_daemon_thread

logger = logging.getLogger(__name__)

# The Stockfish release the app uses. Update all four together when a new
# version ships: the tag, the name the engine reports as its UCI ``id name``,
# the Windows x86-64 archive and its SHA-256 (GitHub lists it as the asset's
# ``digest`` in the release API).
SF_RELEASE_TAG = "sf_19"
SF_RELEASE_NAME = "Stockfish 19"
SF_ASSET = "stockfish-windows-x86-64-universal.zip"
SF_ASSET_SHA256 = "3c8bf1f9ea66a09350a40df4f632288285ac206d99f33ab5842c408fc30b48a7"
SF_DOWNLOAD_URL = (
    "https://github.com/official-stockfish/Stockfish/releases/download/"
    f"{SF_RELEASE_TAG}/{SF_ASSET}"
)

# A download is unpacked and test-run here before it goes next to the other
# engines, so a damaged or unfinished one is never picked up as an engine.
_STAGING_DIR = ".download"


class StockfishDownloadError(Exception):
    """No working Stockfish binary could be obtained. ``str(e)`` is a short,
    user-readable reason."""


@dataclass(frozen=True)
class InstalledEngine:
    path: Path
    name: str  # the UCI ``id name``, e.g. "Stockfish 19"


@dataclass(frozen=True)
class EngineSetup:
    """What ``ensure_stockfish`` settled on."""

    path: Path
    name: str
    # The engine this run replaced (``id name``), if it replaced one.
    replaced: str | None = None
    # Set when the expected release could not be installed and an older
    # engine is used instead: the readable reason.
    update_error: str | None = None


def _sf_dir() -> Path:
    return get_stockfish_dir()


def _popen_kwargs() -> dict[str, object]:
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


def probe_binary(path: Path) -> str | None:
    """Start the binary, ask it for UCI and quit. Returns its ``id name``
    ("" when it answers ``uciok`` without one), or ``None`` when it does not
    start or does not speak UCI."""
    try:
        proc = subprocess.Popen(
            [str(path)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **_popen_kwargs(),  # type: ignore[call-overload]
        )
        try:
            stdout, _ = proc.communicate(input=b"uci\nquit\n", timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            return None
    except Exception:
        logger.debug("Binary check failed for %s", path, exc_info=True)
        return None
    name = ""
    seen_uciok = False
    for raw in stdout.splitlines():
        line = raw.decode("utf-8", "replace").strip()
        if line.startswith("id name ") and not name:
            name = line[len("id name "):].strip()
        elif line == "uciok":
            seen_uciok = True
    return name if seen_uciok else None


def _candidates() -> list[Path]:
    """Every ``stockfish*.exe`` file directly in the engine folder."""
    sf_dir = _sf_dir()
    return sorted(
        f for f in sf_dir.iterdir()
        if f.is_file() and f.name.lower().startswith("stockfish") and f.suffix.lower() == ".exe"
    )


def installed_engines() -> list[InstalledEngine]:
    """The working engines in the engine folder, by file name. Files that
    don't start or don't answer UCI are left out."""
    found: list[InstalledEngine] = []
    for path in _candidates():
        name = probe_binary(path)
        if name is None:
            logger.warning("Ignoring %s: it does not start or does not answer UCI", path.name)
            continue
        found.append(InstalledEngine(path, name))
    return found


def _remove_others(keep: Path) -> None:
    """Delete every other ``stockfish*.exe`` in the engine folder. One that
    can't be deleted (still running) stays until the next start."""
    for path in _candidates():
        if path == keep:
            continue
        try:
            path.unlink()
            logger.info("Removed old Stockfish %s", path.name)
        except OSError as e:
            logger.info("Could not remove old Stockfish %s yet (%s); trying again at the next start",
                        path.name, e)


def _fetch_archive() -> bytes:
    """Download the release archive. Raises ``StockfishDownloadError`` with
    a readable reason."""
    logger.info("Downloading %s from %s", SF_RELEASE_NAME, SF_DOWNLOAD_URL)
    try:
        with httpx.Client(timeout=120.0, follow_redirects=True) as client:
            resp = client.get(SF_DOWNLOAD_URL)
            resp.raise_for_status()
            return resp.content
    except httpx.HTTPStatusError as e:
        logger.warning("Stockfish download failed: HTTP %d", e.response.status_code)
        raise StockfishDownloadError(
            f"The Stockfish download failed (HTTP {e.response.status_code} from GitHub)."
        ) from e
    except httpx.TimeoutException as e:
        logger.warning("Stockfish download timed out")
        raise StockfishDownloadError(
            "The Stockfish download timed out. Check your internet connection."
        ) from e
    except httpx.TransportError as e:
        logger.warning("Stockfish download failed: %s", e)
        raise StockfishDownloadError(
            "Could not download Stockfish: GitHub could not be reached. "
            "Check your internet connection."
        ) from e


def _install_release() -> InstalledEngine:
    """Download the expected release, check its SHA-256, unpack the exe,
    test-run it and put it in the engine folder. Nothing lands in the folder
    unless every step worked. Raises ``StockfishDownloadError``."""
    data = _fetch_archive()
    digest = hashlib.sha256(data).hexdigest()
    if digest != SF_ASSET_SHA256:
        logger.error(
            "Stockfish archive checksum mismatch: expected %s, got %s (%d bytes)",
            SF_ASSET_SHA256, digest, len(data),
        )
        raise StockfishDownloadError(
            "The downloaded Stockfish file was not the expected one (checksum mismatch), "
            "so it was not installed."
        )

    sf_dir = _sf_dir()
    staging = sf_dir / _STAGING_DIR
    try:
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(parents=True, exist_ok=True)
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                exe_names = [
                    n for n in zf.namelist()
                    if n.lower().endswith(".exe") and not n.endswith("/")
                ]
                if not exe_names:
                    raise StockfishDownloadError(
                        "The downloaded Stockfish archive did not contain a program."
                    )
                member = exe_names[0]
                # Just the file name, never the archive's folders.
                exe_name = Path(member).name
                staged = staging / exe_name
                staged.write_bytes(zf.read(member))
        except zipfile.BadZipFile as e:
            raise StockfishDownloadError("The downloaded Stockfish archive was damaged.") from e

        name = probe_binary(staged)
        if name is None:
            raise StockfishDownloadError(
                "The downloaded Stockfish program did not start on this computer."
            )
        if name != SF_RELEASE_NAME:
            raise StockfishDownloadError(
                f"The downloaded program reports itself as {name or 'an unknown engine'}, "
                f"not {SF_RELEASE_NAME}."
            )

        target = sf_dir / exe_name
        os.replace(staged, target)
        logger.info("Installed %s as %s", name, target.name)
        return InstalledEngine(target, name)
    except OSError as e:
        logger.exception("Could not save Stockfish")
        raise StockfishDownloadError(f"Could not save Stockfish to disk: {e}") from e
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def ensure_stockfish_blocking(
    on_download: Callable[[], None] | None = None,
    on_update: Callable[[str], None] | None = None,
) -> EngineSetup:
    """Blocking body of :func:`ensure_stockfish` (network, disk, subprocess).

    ``on_download`` is called (from this thread) right before a first
    download starts; ``on_update`` (with the old engine's ``id name``) right
    before an older engine is about to be replaced. Neither is called when
    the expected release is already there.
    """
    found = installed_engines()
    current = next((e for e in found if e.name == SF_RELEASE_NAME), None)
    if current is not None:
        logger.info("Using %s: %s", current.name, current.path)
        _remove_others(current.path)
        return EngineSetup(current.path, current.name)

    old = found[0] if found else None
    if old is None:
        if on_download is not None:
            on_download()
    else:
        logger.info("%s found (%s); updating to %s", old.name or "Unknown engine",
                    old.path.name, SF_RELEASE_NAME)
        if on_update is not None:
            on_update(old.name)

    try:
        new = _install_release()
    except StockfishDownloadError as e:
        if old is None:
            logger.error("Could not obtain a working Stockfish binary: %s", e)
            raise
        logger.warning("Could not update to %s, keeping %s: %s", SF_RELEASE_NAME, old.name, e)
        return EngineSetup(old.path, old.name, update_error=str(e))

    _remove_others(new.path)
    return EngineSetup(new.path, new.name, replaced=old.name if old else None)


async def ensure_stockfish(
    on_download: Callable[[], None] | None = None,
    on_update: Callable[[str], None] | None = None,
) -> EngineSetup:
    """Ensure a working Stockfish binary exists, downloading or updating it
    when needed (see the module docstring).

    The work (HTTP download, file writes, test-running the binary) is
    blocking, so it runs in a separate thread and never stalls the event
    loop (see ``run_in_daemon_thread`` for why not ``asyncio.to_thread``).
    Raises ``StockfishDownloadError`` with a readable reason when no engine
    at all could be obtained.
    """
    return await run_in_daemon_thread(
        lambda: ensure_stockfish_blocking(on_download, on_update), "stockfish-download",
    )
