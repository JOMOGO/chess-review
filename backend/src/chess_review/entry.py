"""Application entry point. Launches native window with embedded backend."""

import html
import logging
import os
import socket
import sys
import threading
import time
from typing import Any

import httpx
import uvicorn

from chess_review import window_state
from chess_review.util.paths import get_log_path, get_webview_dir, get_window_state_path
from chess_review.util.single_instance import (
    AFTER_UPDATE_ARG,
    AFTER_UPDATE_WAIT_S,
    InstanceLock,
    acquire_instance_lock,
    activate_existing_window,
    show_already_running,
    wait_for_instance_lock,
)

logger = logging.getLogger(__name__)

_LOG_FILE = get_log_path()


def _pin_webview2_user_data_dir() -> None:
    """Make WebView2 store its profile under <app data>/webview/.

    Without this, Edge WebView2 keeps its user-data folder next to the .exe
    (``<dist>/EBWebView``). Every clean rebuild wipes ``dist/``, which wipes
    that folder — so localStorage (saved player, theme, etc.) is lost on
    every new build. Pinning the folder to app-data keeps it across rebuilds.

    Must run BEFORE ``import webview`` because pywebview reads the env var
    when the WebView2 control initialises.
    """
    if "WEBVIEW2_USER_DATA_FOLDER" not in os.environ:
        webview_dir = get_webview_dir()
        webview_dir.mkdir(parents=True, exist_ok=True)
        os.environ["WEBVIEW2_USER_DATA_FOLDER"] = str(webview_dir)


_pin_webview2_user_data_dir()

import webview  # noqa: E402 — must be imported after env var is set


def _find_free_port() -> int:
    """Pick a port, preferring ``settings.port`` so localStorage persists.

    WebView2 keys ``localStorage`` per origin, and the origin includes the
    port — so a random port on every launch gives every launch a different
    origin and an empty ``localStorage`` (no stored player, no theme, no
    nothing). Sticking to a fixed port keeps the origin stable across
    launches. Fall back to an OS-assigned free port if the configured one
    is genuinely busy (another program holding it, e.g. a dev server; a
    second instance of the app never gets here, see ``main``).
    """
    from chess_review.config import settings

    preferred = settings.port
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", preferred))
        return preferred
    except OSError:
        pass
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_for_server(url: str, thread: threading.Thread, timeout: float = 30.0) -> bool:
    """Poll the health endpoint until the server is up.

    The API answers as soon as the tables exist (migrations, the Stockfish
    download etc. run afterwards and the page shows their progress), so
    this normally takes a second or two. Gives up early when the server
    thread has died (port taken, lifespan failed).
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            resp = httpx.get(f"{url}/api/health", timeout=2.0)
            if resp.status_code == 200:
                return True
        except Exception:
            pass
        if not thread.is_alive():
            return False
        time.sleep(0.3)
    return False


def _error_page(message: str) -> str:
    """A small self-contained page for when the app can't start."""
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><title>Chess Review</title>
<style>
  body {{ background:#1a1a2e; color:#e5e7eb; font-family:system-ui,sans-serif;
         display:flex; align-items:center; justify-content:center; height:100vh; margin:0; }}
  .card {{ background:#16162a; border:1px solid #374151; border-radius:8px;
          padding:24px 28px; max-width:560px; }}
  h1 {{ font-size:18px; margin:0 0 8px; color:#f87171; }}
  p {{ font-size:14px; line-height:1.5; color:#9ca3af; margin:8px 0; }}
  code {{ background:#0f0f1f; padding:2px 6px; border-radius:4px; color:#e5e7eb;
          word-break:break-all; user-select:all; }}
</style></head>
<body><div class="card">
  <h1>Chess Review could not start</h1>
  <p>{html.escape(message)}</p>
  <p>Details are in the log file:<br><code>{html.escape(str(_LOG_FILE))}</code></p>
  <p>Close this window and start Chess Review again. If it keeps happening,
     the log file shows what went wrong.</p>
</div></body></html>"""


def _show_error_window(message: str) -> None:
    webview.create_window(
        "Chess Review", html=_error_page(message), width=720, height=420,
    )
    webview.start(private_mode=False)


def _ensure_file_logging() -> None:
    """Log to the app's log file even when ``chess_review.main`` (which
    normally configures logging) failed to import."""
    if not logging.getLogger().handlers:
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
            handlers=[logging.FileHandler(str(_LOG_FILE), encoding="utf-8")],
        )


# Held for the whole run; Windows releases it when the process ends.
_instance_lock: InstanceLock | None = None


def take_instance_lock(args: list[str]) -> InstanceLock | None:
    """The single-instance lock, or ``None`` when another instance has it.

    After a silent self-update the installer starts the new version with
    ``--after-update`` right after closing the old one; that start waits
    (up to ``AFTER_UPDATE_WAIT_S``) for the old process to let go of the
    lock. Any other start checks once.
    """
    if AFTER_UPDATE_ARG in args:
        return wait_for_instance_lock(AFTER_UPDATE_WAIT_S)
    return acquire_instance_lock()


def window_url(base_url: str) -> str:
    """The address the window opens. The version in the query makes it a
    different address after every update, so the embedded browser cannot
    answer it with the previous version's start page from its cache (it did
    after the update to 2.2.0: the old interface on the new backend)."""
    from chess_review.util.version import get_version

    return f"{base_url}/?v={get_version()}"


def _screens() -> list[window_state.Rect]:
    """The screens as pywebview reports them; empty when it cannot tell."""
    try:
        return [window_state.Rect(int(s.x), int(s.y), int(s.width), int(s.height))
                for s in webview.screens]
    except Exception:
        logger.warning("Could not read the screens; the window opens centred", exc_info=True)
        return []


def _opening_window_state() -> window_state.WindowState:
    saved = window_state.load(get_window_state_path())
    return window_state.restore(saved, _screens())


def _remember_window_state(window: Any, opened: window_state.WindowState) -> None:
    """Follow the window's events and save its state when it closes."""
    tracker = window_state.WindowTracker(opened)
    window.events.moved += tracker.on_moved
    window.events.resized += tracker.on_resized
    window.events.maximized += tracker.on_maximized
    window.events.minimized += tracker.on_minimized
    window.events.restored += tracker.on_restored

    def on_closing() -> None:
        # Runs on the window's thread before it closes: the bounds read
        # here are the window's own.
        try:
            current: tuple[int, int, int, int] | None = (
                int(window.x), int(window.y), int(window.width), int(window.height))
        except Exception:
            current = None
        window_state.save(get_window_state_path(), tracker.state_at_close(current))

    window.events.closing += on_closing


def main() -> None:
    global _instance_lock
    # Before anything touches the database or picks a port: a second start
    # only brings the running window forward (or says it is running) and
    # exits without starting a server.
    _instance_lock = take_instance_lock(sys.argv[1:])
    if _instance_lock is None:
        if not activate_existing_window():
            show_already_running()
        return

    try:
        from chess_review.main import app  # direct import — works in frozen exe
    except Exception:
        _ensure_file_logging()
        logger.exception("Could not load the application")
        _show_error_window("The application could not be loaded.")
        return

    port = _find_free_port()
    url = f"http://127.0.0.1:{port}"

    server = uvicorn.Server(
        uvicorn.Config(
            app,  # pass app object directly
            host="127.0.0.1",
            port=port,
            log_level="info",
        )
    )
    # uvicorn logs its own errors (port in use, lifespan failure) to stderr
    # only, which the windowed .exe doesn't have; send them to the log file.
    for handler in logging.getLogger().handlers:
        if isinstance(handler, logging.FileHandler):
            logging.getLogger("uvicorn.error").addHandler(handler)

    # Run uvicorn in a background thread
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    if not _wait_for_server(url, thread):
        if thread.is_alive():
            logger.error("Server did not answer on %s within 30 seconds", url)
            message = f"The built-in server did not respond (port {port})."
        else:
            logger.error("Server stopped during startup (port %d)", port)
            message = (
                f"The built-in server stopped while starting (port {port}). "
                "Another program may be using the port, or the database could "
                "not be opened."
            )
        server.should_exit = True
        _show_error_window(message)
        thread.join(timeout=5)
        return

    # Open native window where it was last closed (window_state.py).
    opened = _opening_window_state()
    window = webview.create_window(
        "Chess Review",
        window_url(url),
        width=opened.width,
        height=opened.height,
        x=opened.x,
        y=opened.y,
        maximized=opened.maximized,
        min_size=window_state.MIN_SIZE,
    )
    if window is not None:
        _remember_window_state(window, opened)
    webview.start(private_mode=False)

    # Window closed — shut down server
    server.should_exit = True
    thread.join(timeout=5)


if __name__ == "__main__":
    main()
