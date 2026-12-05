"""Auto-download the optimal Stockfish binary on first run."""

import logging
import subprocess
import sys
import tempfile
import zipfile
from collections.abc import Callable
from pathlib import Path

import httpx

from chess_review.engine.cpu_detect import detect_best_tier
from chess_review.util.paths import get_stockfish_dir, get_stockfish_path
from chess_review.util.threads import run_in_daemon_thread

logger = logging.getLogger(__name__)

# GitHub release tag — update when new Stockfish version ships
SF_RELEASE_TAG = "sf_18"
SF_DOWNLOAD_BASE = (
    f"https://github.com/official-stockfish/Stockfish/releases/download/{SF_RELEASE_TAG}"
)


class StockfishDownloadError(Exception):
    """No working Stockfish binary could be obtained. ``str(e)`` is a short,
    user-readable reason."""


def _download_url(tier: str) -> str:
    return f"{SF_DOWNLOAD_BASE}/stockfish-windows-x86-64-{tier}.zip"


def _sf_dir() -> Path:
    return get_stockfish_dir()


def _find_existing() -> Path | None:
    """Return an existing Stockfish exe in the app's engine cache, if any."""
    target = get_stockfish_path()
    if target.exists() and target.is_file():
        return target
    sf_dir = _sf_dir()
    for f in sf_dir.iterdir():
        if f.name.startswith("stockfish") and f.suffix == ".exe":
            return f
    return None


def _verify_binary(path: Path) -> bool:
    """Check that the binary starts and responds to UCI."""
    try:
        kwargs: dict[str, object] = {}
        if sys.platform == "win32":
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        proc = subprocess.Popen(
            [str(path)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **kwargs,
        )
        try:
            stdout, _ = proc.communicate(input=b"uci\nquit\n", timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            return False
        return b"uciok" in stdout
    except Exception:
        logger.debug("Binary verification failed for %s", path, exc_info=True)
        return False


def _download_and_extract(tier: str) -> Path:
    """Download a Stockfish zip for the given tier and extract the exe.

    Raises ``StockfishDownloadError`` with a readable reason on failure.
    """
    url = _download_url(tier)
    sf_dir = _sf_dir()
    logger.info("Downloading Stockfish (%s) from %s", tier, url)

    tmp_path: Path | None = None
    try:
        with httpx.Client(timeout=120.0, follow_redirects=True) as client:
            resp = client.get(url)
            resp.raise_for_status()

        with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tmp:
            tmp_path = Path(tmp.name)
            tmp.write(resp.content)

        with zipfile.ZipFile(tmp_path) as zf:
            exe_names = [n for n in zf.namelist() if n.endswith(".exe")]
            if not exe_names:
                raise StockfishDownloadError(
                    "The downloaded Stockfish archive did not contain a program."
                )
            name = exe_names[0]
            data = zf.read(name)
            # Use just the filename, not any subdirectory path
            out_path = sf_dir / Path(name).name
            out_path.write_bytes(data)
            logger.info("Extracted %s (%d MB)", out_path.name, len(data) // (1024 * 1024))
            return out_path

    except StockfishDownloadError:
        raise
    except httpx.HTTPStatusError as e:
        logger.warning("Download failed for tier %s: HTTP %d", tier, e.response.status_code)
        raise StockfishDownloadError(
            f"The Stockfish download failed (HTTP {e.response.status_code} from GitHub)."
        ) from e
    except httpx.TimeoutException as e:
        logger.warning("Download timed out for tier %s", tier)
        raise StockfishDownloadError(
            "The Stockfish download timed out. Check your internet connection."
        ) from e
    except httpx.TransportError as e:
        logger.warning("Download failed for tier %s: %s", tier, e)
        raise StockfishDownloadError(
            "Could not download Stockfish: GitHub could not be reached. "
            "Check your internet connection."
        ) from e
    except zipfile.BadZipFile as e:
        logger.warning("Downloaded file for tier %s is not a valid zip", tier)
        raise StockfishDownloadError("The downloaded Stockfish archive was damaged.") from e
    except OSError as e:
        logger.exception("Could not save Stockfish for tier %s", tier)
        raise StockfishDownloadError(f"Could not save Stockfish to disk: {e}") from e
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def ensure_stockfish_blocking(on_download: Callable[[], None] | None = None) -> Path:
    """Blocking body of :func:`ensure_stockfish` (network, disk, subprocess).

    ``on_download`` is called (from this thread) right before a download
    starts, so the caller can report it; it is not called when a working
    binary is already present.
    """
    existing = _find_existing()
    if existing and _verify_binary(existing):
        logger.info("Using existing Stockfish: %s", existing)
        return existing

    if on_download is not None:
        on_download()
    tier = detect_best_tier()
    logger.info("Detected best Stockfish tier: %s", tier)

    tiers = [tier] if tier == "x86-64" else [tier, "x86-64"]
    reason = "Stockfish could not be downloaded."
    for t in tiers:
        try:
            path = _download_and_extract(t)
        except StockfishDownloadError as e:
            reason = str(e)
            # A network problem won't go away by trying the next tier.
            if isinstance(e.__cause__, httpx.TransportError):
                break
            continue
        if _verify_binary(path):
            logger.info("Stockfish %s verified OK", t)
            return path
        logger.warning("Stockfish %s failed verification", t)
        path.unlink(missing_ok=True)
        reason = "The downloaded Stockfish program did not start on this computer."

    logger.error("Could not obtain a working Stockfish binary: %s", reason)
    raise StockfishDownloadError(reason)


async def ensure_stockfish(on_download: Callable[[], None] | None = None) -> Path:
    """Ensure a working Stockfish binary exists. Downloads if needed.

    The work (HTTP download, file writes, test-running the binary) is
    blocking, so it runs in a separate thread and never stalls the event
    loop (see ``run_in_daemon_thread`` for why not ``asyncio.to_thread``).
    Returns the path to the binary; raises ``StockfishDownloadError`` with a
    readable reason when none could be obtained.
    """
    return await run_in_daemon_thread(
        lambda: ensure_stockfish_blocking(on_download), "stockfish-download",
    )
