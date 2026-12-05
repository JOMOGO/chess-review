"""One running app at a time.

A second start of the desktop app would otherwise run its own server on
another port against the same database (migrations, recovery and analysis
twice) and, because WebView2 keys localStorage by port, show an empty app.

The lock is a named Windows mutex. Windows closes a process's handles when
it ends, crash or not, so a crashed instance never blocks the next start.
Only ``entry.main`` (the desktop app) takes it; ``uvicorn --reload`` in dev
mode never imports ``entry`` and is not affected. Stdlib + ctypes only; this
module must not import ``webview``.
"""

from __future__ import annotations

import ctypes
import logging
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

# ``Local\``: per Windows session, like the per-user data folder.
MUTEX_NAME = "Local\\ChessReview.SingleInstance"
WINDOW_TITLE = "Chess Review"

# Passed by the installer when it relaunches the app after a silent
# self-update (see installer/chess-review.iss). The old instance is closed by
# the Windows Restart Manager just before; should it still be winding down
# (its handles, and so the mutex, are only gone once the process has ended),
# the new one waits for the lock instead of saying "already running" and
# leaving the user with no app at all.
AFTER_UPDATE_ARG = "--after-update"
AFTER_UPDATE_WAIT_S = 30.0

ERROR_ALREADY_EXISTS = 183
ERROR_ACCESS_DENIED = 5

_SW_RESTORE = 9
_MB_OK = 0x0
_MB_ICONINFORMATION = 0x40
_MB_SETFOREGROUND = 0x10000


@dataclass
class InstanceLock:
    """Held for as long as the app runs. ``handle`` is ``None`` when no
    real lock could be taken (not Windows, or an unexpected API failure):
    the app then starts anyway rather than refusing to run."""

    handle: int | None

    def release(self) -> None:
        if self.handle is not None and sys.platform == "win32":
            _kernel32().CloseHandle(self.handle)
        self.handle = None


def lock_outcome(handle: int | None, last_error: int) -> str:
    """What a ``CreateMutexW`` result means: ``acquired`` (we hold it),
    ``taken`` (another instance holds it) or ``failed`` (no lock at all).

    * a handle and ``ERROR_ALREADY_EXISTS``: the mutex existed already;
    * no handle and ``ERROR_ACCESS_DENIED``: it exists, created under
      another security context, so it is taken as well;
    * no handle otherwise: the call failed.
    """
    if handle:
        return "taken" if last_error == ERROR_ALREADY_EXISTS else "acquired"
    return "taken" if last_error == ERROR_ACCESS_DENIED else "failed"


def _kernel32() -> Any:
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    k32.CreateMutexW.restype = wintypes.HANDLE
    k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    k32.CloseHandle.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    return k32


def acquire_instance_lock(name: str = MUTEX_NAME) -> InstanceLock | None:
    """Take the app-wide lock. Returns ``None`` when another instance holds
    it; otherwise a lock to keep for the life of the process."""
    if sys.platform != "win32":
        return InstanceLock(None)
    k32 = _kernel32()
    handle = k32.CreateMutexW(None, False, name)
    outcome = lock_outcome(handle, ctypes.get_last_error())  # type: ignore[attr-defined]
    if outcome == "acquired":
        return InstanceLock(int(handle))
    if handle:
        k32.CloseHandle(handle)
    if outcome == "taken":
        return None
    logger.warning("Could not create the single-instance lock; starting anyway")
    return InstanceLock(None)


def wait_for_instance_lock(
    timeout: float,
    name: str = MUTEX_NAME,
    *,
    interval: float = 0.25,
    acquire: Callable[[str], InstanceLock | None] = acquire_instance_lock,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> InstanceLock | None:
    """Like ``acquire_instance_lock``, but keep trying for up to ``timeout``
    seconds while another instance holds the lock. ``None`` when it is
    still held after that."""
    deadline = clock() + timeout
    while True:
        lock = acquire(name)
        if lock is not None:
            return lock
        if clock() >= deadline:
            return None
        sleep(interval)


def activate_existing_window(title: str = WINDOW_TITLE) -> bool:
    """Bring the running instance's window to the front. ``False`` when it
    can't be found (still starting) or Windows refused to switch."""
    if sys.platform != "win32":
        return False
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
    user32.FindWindowW.restype = wintypes.HWND
    user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    hwnd = user32.FindWindowW(None, title)
    if not hwnd:
        return False
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, _SW_RESTORE)
    return bool(user32.SetForegroundWindow(hwnd))


def show_already_running(title: str = WINDOW_TITLE) -> None:
    """A small native message box; no web view, no server."""
    if sys.platform != "win32":
        return
    user32 = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
    user32.MessageBoxW(
        None,
        "Chess Review is already running.",
        title,
        _MB_OK | _MB_ICONINFORMATION | _MB_SETFOREGROUND,
    )
