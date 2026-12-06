"""Size, place and maximized state of the app window, kept between starts.

``entry.py`` reads the saved state before it opens the window and saves it
when the window closes. Everything here is plain logic without ``webview``,
so it can be tested; ``entry.py`` only feeds it pywebview's numbers.

What pywebview (6.x, WinForms + EdgeChromium) offers, and what is used:

* ``create_window(width, height, x, y, maximized, min_size)``: all in
  pywebview's logical pixels (it multiplies by the window's DPI scale).
  ``width``/``height`` are the outer size of the window, title bar and
  borders included.
* ``window.x``, ``.y``, ``.width``, ``.height`` read the window's current
  bounds in the same units. They are read once, in the ``closing`` event,
  which pywebview runs synchronously on the window's own thread: the one
  moment the numbers are certain.
* ``maximized``, ``minimized``, ``restored``, ``resized`` and ``moved``
  events. pywebview runs each handler on a new thread, so they can arrive
  out of order: the ``resized`` of a maximize may come before or after the
  ``maximized`` itself. ``WindowTracker`` therefore only uses them for what
  the close cannot tell: the normal bounds of a window that is closed
  while maximized or minimized, and whether it was maximized.
* ``webview.screens``: the screens, with ``x``, ``y``, ``width``,
  ``height`` as pywebview reports them (its own code centres a window on a
  screen with these numbers in the same units as ``x``/``y`` above).

A saved window that no longer lands on a screen (a screen that was
unplugged, another arrangement) opens centred on the main screen instead,
at the saved size as far as that screen allows.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

# Outer window size on a first start (the content area is a little smaller).
DEFAULT_SIZE = (1280, 860)
# Outer size: the borders take about 16 px, so the page gets at least
# 400 CSS px of width (the narrowest width the interface is made for).
MIN_SIZE = (416, 600)

# A minimized window reports a position around -32000.
_OFFSCREEN = -10_000
# Part of the title bar that must be on a screen to keep a saved position:
# enough to grab and drag the window.
_GRAB_HEIGHT = 32
_GRAB_MIN_W = 120
_GRAB_MIN_H = 16
# Events this close before a maximize/minimize belong to that change.
_RACE_S = 0.5


@dataclass(frozen=True)
class Rect:
    x: int
    y: int
    width: int
    height: int

    def intersection(self, other: Rect) -> tuple[int, int]:
        """Width and height of the overlap (0 when they do not touch)."""
        w = min(self.x + self.width, other.x + other.width) - max(self.x, other.x)
        h = min(self.y + self.height, other.y + other.height) - max(self.y, other.y)
        return max(0, w), max(0, h)

    def contains_point(self, x: int, y: int) -> bool:
        return self.x <= x < self.x + self.width and self.y <= y < self.y + self.height


@dataclass(frozen=True)
class WindowState:
    """Where the window opens. ``x``/``y`` ``None``: centred by pywebview."""

    width: int
    height: int
    x: int | None = None
    y: int | None = None
    maximized: bool = False

    def to_json(self) -> str:
        return json.dumps({
            "width": self.width, "height": self.height, "x": self.x, "y": self.y,
            "maximized": self.maximized,
        })

    @classmethod
    def from_json(cls, raw: str) -> WindowState | None:
        try:
            data = json.loads(raw)
            if not isinstance(data, dict):
                return None
            width, height = data["width"], data["height"]
            x, y = data.get("x"), data.get("y")
            maximized = data.get("maximized", False)
            if not all(type(v) is int for v in (width, height)):
                return None
            if not all(v is None or type(v) is int for v in (x, y)) or (x is None) != (y is None):
                return None
            if type(maximized) is not bool or width <= 0 or height <= 0:
                return None
            return cls(width=width, height=height, x=x, y=y, maximized=maximized)
        except (ValueError, KeyError, TypeError):
            return None


def load(path: Path) -> WindowState | None:
    """The saved state, or ``None`` when there is none or it is unreadable."""
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as e:
        logger.warning("Could not read the saved window position: %s", e)
        return None
    state = WindowState.from_json(raw)
    if state is None:
        logger.warning("Ignoring an unreadable saved window position in %s", path)
    return state


def save(path: Path, state: WindowState) -> None:
    """Write the state; a failure is logged, never raised (the app is closing)."""
    tmp = path.with_name(path.name + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(state.to_json(), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as e:
        logger.warning("Could not save the window position: %s", e)
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def main_screen(screens: Sequence[Rect]) -> Rect | None:
    """The screen holding the point (0, 0) (Windows' main screen), else the first."""
    for s in screens:
        if s.contains_point(0, 0):
            return s
    return screens[0] if screens else None


def _clamp_size(width: int, height: int, screen: Rect | None,
                minimum: tuple[int, int]) -> tuple[int, int]:
    if screen is not None:
        width = min(width, screen.width)
        height = min(height, screen.height)
    return max(width, minimum[0]), max(height, minimum[1])


def restore(saved: WindowState | None, screens: Sequence[Rect],
            default: tuple[int, int] = DEFAULT_SIZE,
            minimum: tuple[int, int] = MIN_SIZE) -> WindowState:
    """Where to open the window, from the saved state and the screens now.

    * Nothing saved: the default size (at most the main screen), centred.
    * A saved position whose title bar is (partly) on a screen: kept, the
      size at most that screen's; a window larger than its screen moves to
      the screen's corner.
    * A saved position on no screen: centred on the main screen, the saved
      size at most that screen's.
    * Never smaller than ``minimum``. ``maximized`` is kept.
    """
    primary = main_screen(screens)
    if saved is None:
        w, h = _clamp_size(*default, primary, minimum)
        return WindowState(width=w, height=h)
    if saved.x is not None and saved.y is not None and screens:
        grab = Rect(saved.x, saved.y, saved.width, _GRAB_HEIGHT)
        best: Rect | None = None
        best_area = 0
        for s in screens:
            w, h = grab.intersection(s)
            if w >= min(_GRAB_MIN_W, saved.width) and h >= _GRAB_MIN_H and w * h > best_area:
                best, best_area = s, w * h
        if best is not None:
            w, h = _clamp_size(saved.width, saved.height, best, minimum)
            x, y = saved.x, saved.y
            if x + w > best.x + best.width:
                x = max(best.x, best.x + best.width - w)
            if y + h > best.y + best.height:
                y = max(best.y, best.y + best.height - h)
            return WindowState(width=w, height=h, x=x, y=y, maximized=saved.maximized)
    w, h = _clamp_size(saved.width, saved.height, primary, minimum)
    return WindowState(width=w, height=h, maximized=saved.maximized)


@dataclass
class _Bounds:
    x: int | None
    y: int | None
    width: int
    height: int


class WindowTracker:
    """Follows pywebview's window events (from any thread) and tells, at
    close, what to save.

    The normal bounds come from ``moved``/``resized`` while the window is
    neither maximized nor minimized. Because the events can arrive out of
    order, the bounds reported in the ``_RACE_S`` seconds before a
    maximize or minimize are taken back: they are most likely that change's
    own (the maximized size, the minimized position)."""

    def __init__(self, opened: WindowState, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._maximized = opened.maximized
        self._minimized = False
        # (time, bounds) of every accepted change; the first is the opening.
        start = _Bounds(opened.x, opened.y, opened.width, opened.height)
        self._history: list[tuple[float, _Bounds]] = [(float("-inf"), start)]

    @property
    def _normal(self) -> _Bounds:
        return self._history[-1][1]

    def _record(self, change: Callable[[_Bounds], _Bounds]) -> None:
        if self._maximized or self._minimized:
            return
        self._history.append((self._clock(), change(self._normal)))
        del self._history[:-50]

    def _take_back_recent(self) -> None:
        cutoff = self._clock() - _RACE_S
        while len(self._history) > 1 and self._history[-1][0] >= cutoff:
            self._history.pop()

    def on_moved(self, x: int, y: int) -> None:
        if x <= _OFFSCREEN or y <= _OFFSCREEN:
            return
        with self._lock:
            self._record(lambda b: _Bounds(x, y, b.width, b.height))

    def on_resized(self, width: int, height: int) -> None:
        if width <= 0 or height <= 0:
            return
        with self._lock:
            self._record(lambda b: _Bounds(b.x, b.y, width, height))

    def on_maximized(self) -> None:
        with self._lock:
            if not self._maximized and not self._minimized:
                self._take_back_recent()
            self._maximized = True
            self._minimized = False

    def on_minimized(self) -> None:
        with self._lock:
            if not self._maximized and not self._minimized:
                self._take_back_recent()
            self._minimized = True

    def on_restored(self) -> None:
        """Back from minimized (to maximized or normal) or from maximized.
        pywebview sends it for both, and a window minimized from maximized
        comes back maximized, which a later ``maximized`` event confirms."""
        with self._lock:
            if self._minimized:
                self._minimized = False
            else:
                self._maximized = False

    def state_at_close(self, current: tuple[int, int, int, int] | None) -> WindowState:
        """What to save. ``current`` is ``(x, y, width, height)`` read from
        the window in the ``closing`` event, or ``None`` when it could not
        be read; it counts only for a window that is in its normal state."""
        with self._lock:
            normal = self._normal
            maximized, minimized = self._maximized, self._minimized
        if (current is not None and not maximized and not minimized
                and current[0] > _OFFSCREEN and current[1] > _OFFSCREEN
                and current[2] > 0 and current[3] > 0):
            x, y, w, h = current
            return WindowState(width=w, height=h, x=x, y=y, maximized=False)
        return WindowState(width=normal.width, height=normal.height, x=normal.x, y=normal.y,
                           maximized=maximized)
