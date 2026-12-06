"""The app window opens where it was closed (``window_state.py``).

Only the logic is tested: pywebview's window cannot be opened here. The
events are fed in the orders pywebview can deliver them in (each handler
runs on its own thread, so a maximize's ``resized`` may come before or
after its ``maximized``).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from chess_review import window_state
from chess_review.util import paths
from chess_review.window_state import MIN_SIZE, Rect, WindowState, WindowTracker, restore

MAIN = Rect(0, 0, 1920, 1080)
LEFT = Rect(-2560, 0, 2560, 1440)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def tick(self, seconds: float) -> None:
        self.now += seconds


# --- saving and loading ---------------------------------------------------------------------

def test_save_and_load_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "window.json"
    state = WindowState(width=1500, height=900, x=-2000, y=40, maximized=True)
    window_state.save(path, state)
    assert window_state.load(path) == state
    assert not (tmp_path / "window.json.tmp").exists()


def test_nothing_saved_yet(tmp_path: Path) -> None:
    assert window_state.load(tmp_path / "window.json") is None


@pytest.mark.parametrize("raw", [
    "", "not json", "[]", "{}", '{"width": 800}',
    '{"width": "800", "height": 600}',
    '{"width": 800, "height": 600, "x": 10}',            # x without y
    '{"width": 800, "height": 600, "x": 1.5, "y": 2}',
    '{"width": 0, "height": 600}',
    '{"width": 800, "height": 600, "maximized": "yes"}',
    '{"width": true, "height": 600}',
])
def test_an_unreadable_file_is_ignored(tmp_path: Path, raw: str) -> None:
    path = tmp_path / "window.json"
    path.write_text(raw, encoding="utf-8")
    assert window_state.load(path) is None


def test_a_failed_save_does_not_raise(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    # The parent "folder" is a file: writing fails, the app still closes.
    window_state.save(blocker / "window.json", WindowState(width=800, height=600))


def test_the_file_lies_in_the_app_data_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path))
    assert paths.get_window_state_path() == tmp_path.resolve() / "window.json"


# --- where the window opens -----------------------------------------------------------------

def test_first_start_uses_the_default_size_centred() -> None:
    assert restore(None, [MAIN]) == WindowState(width=1280, height=860)


def test_first_start_on_a_small_screen_fits_the_screen() -> None:
    assert restore(None, [Rect(0, 0, 1024, 768)]) == WindowState(width=1024, height=768)


def test_first_start_without_screen_information() -> None:
    assert restore(None, []) == WindowState(width=1280, height=860)


def test_a_saved_window_on_a_screen_opens_where_it_was() -> None:
    saved = WindowState(width=1000, height=700, x=200, y=100)
    assert restore(saved, [MAIN]) == saved


def test_a_saved_window_on_the_second_screen() -> None:
    saved = WindowState(width=1600, height=1000, x=-2400, y=100, maximized=True)
    assert restore(saved, [MAIN, LEFT]) == saved


def test_the_screen_was_unplugged_so_it_opens_centred_on_the_main_screen() -> None:
    saved = WindowState(width=1600, height=1000, x=-2400, y=100)
    assert restore(saved, [MAIN]) == WindowState(width=1600, height=1000)


def test_a_maximized_window_of_an_unplugged_screen_stays_maximized() -> None:
    saved = WindowState(width=2000, height=1300, x=-2400, y=100, maximized=True)
    assert restore(saved, [MAIN]) == WindowState(width=1920, height=1080, maximized=True)


def test_only_a_sliver_of_the_title_bar_on_screen_is_not_enough() -> None:
    # 40 px of the title bar would show on the main screen: too little to grab.
    saved = WindowState(width=1000, height=700, x=1880, y=100)
    assert restore(saved, [MAIN]) == WindowState(width=1000, height=700)


def test_a_title_bar_above_the_screen_is_not_on_it() -> None:
    saved = WindowState(width=1000, height=700, x=100, y=-500)
    assert restore(saved, [MAIN]) == WindowState(width=1000, height=700)


def test_a_window_that_runs_off_the_bottom_right_is_kept_on_its_screen() -> None:
    saved = WindowState(width=1000, height=700, x=1500, y=900)
    assert restore(saved, [MAIN]) == WindowState(width=1000, height=700, x=920, y=380)


def test_a_window_larger_than_its_screen_is_shrunk_to_it() -> None:
    saved = WindowState(width=3000, height=2000, x=10, y=10)
    assert restore(saved, [MAIN]) == WindowState(width=1920, height=1080, x=0, y=0)


def test_never_smaller_than_the_minimum() -> None:
    saved = WindowState(width=200, height=150, x=100, y=100)
    restored = restore(saved, [MAIN])
    assert (restored.width, restored.height) == MIN_SIZE


def test_the_minimum_leaves_400_css_px_for_the_page() -> None:
    # The outer size includes about 8 px of border on each side.
    assert MIN_SIZE[0] - 16 >= 400


def test_the_main_screen_is_the_one_at_the_origin() -> None:
    saved = WindowState(width=1600, height=1000, x=5000, y=5000)
    assert restore(saved, [LEFT, MAIN]) == WindowState(width=1600, height=1000)
    assert window_state.main_screen([LEFT, MAIN]) == MAIN


# --- following the window -------------------------------------------------------------------

OPENED = WindowState(width=1280, height=860, x=100, y=50)


def test_closing_in_the_normal_state_saves_the_bounds_read_at_close() -> None:
    tracker = WindowTracker(OPENED, clock=Clock())
    tracker.on_moved(300, 200)
    assert tracker.state_at_close((310, 210, 1000, 700)) == WindowState(
        width=1000, height=700, x=310, y=210)


def test_without_a_reading_at_close_the_events_count() -> None:
    clock = Clock()
    tracker = WindowTracker(OPENED, clock=clock)
    tracker.on_moved(300, 200)
    clock.tick(5)
    tracker.on_resized(1000, 700)
    assert tracker.state_at_close(None) == WindowState(width=1000, height=700, x=300, y=200)


@pytest.mark.parametrize("resize_first", [True, False])
def test_closing_while_maximized_keeps_the_normal_bounds(resize_first: bool) -> None:
    clock = Clock()
    tracker = WindowTracker(OPENED, clock=clock)
    tracker.on_resized(1100, 750)
    clock.tick(10)
    # The maximize: its resized/moved may arrive before or after `maximized`.
    if resize_first:
        tracker.on_resized(1936, 1048)
        tracker.on_moved(-8, -8)
        clock.tick(0.05)
        tracker.on_maximized()
    else:
        tracker.on_maximized()
        tracker.on_resized(1936, 1048)
        tracker.on_moved(-8, -8)
    clock.tick(30)
    # Read at close, the window reports its maximized bounds: not those.
    assert tracker.state_at_close((-8, -8, 1936, 1048)) == WindowState(
        width=1100, height=750, x=100, y=50, maximized=True)


def test_restoring_from_maximized_and_moving_counts_again() -> None:
    clock = Clock()
    tracker = WindowTracker(OPENED, clock=clock)
    tracker.on_maximized()
    clock.tick(5)
    tracker.on_restored()
    clock.tick(5)
    tracker.on_moved(400, 300)
    assert tracker.state_at_close(None) == WindowState(width=1280, height=860, x=400, y=300)


def test_closing_while_minimized_from_normal() -> None:
    clock = Clock()
    tracker = WindowTracker(OPENED, clock=clock)
    tracker.on_moved(300, 200)
    clock.tick(10)
    tracker.on_moved(-32000, -32000)
    tracker.on_minimized()
    clock.tick(10)
    assert tracker.state_at_close((-32000, -32000, 160, 28)) == WindowState(
        width=1280, height=860, x=300, y=200)


def test_closing_while_minimized_from_maximized_reopens_maximized() -> None:
    clock = Clock()
    tracker = WindowTracker(OPENED, clock=clock)
    tracker.on_maximized()
    clock.tick(10)
    tracker.on_minimized()
    clock.tick(10)
    assert tracker.state_at_close(None) == WindowState(
        width=1280, height=860, x=100, y=50, maximized=True)


def test_back_from_minimized_to_maximized_is_still_maximized() -> None:
    clock = Clock()
    tracker = WindowTracker(OPENED, clock=clock)
    tracker.on_maximized()
    clock.tick(10)
    tracker.on_minimized()
    clock.tick(10)
    tracker.on_restored()
    clock.tick(10)
    assert tracker.state_at_close((-8, -8, 1936, 1048)).maximized is True


def test_a_window_opened_maximized_starts_as_maximized() -> None:
    tracker = WindowTracker(WindowState(width=1100, height=750, x=10, y=10, maximized=True),
                            clock=Clock())
    tracker.on_resized(1936, 1048)
    assert tracker.state_at_close((-8, -8, 1936, 1048)) == WindowState(
        width=1100, height=750, x=10, y=10, maximized=True)


def test_entry_saves_the_window_when_it_closes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The glue in entry.py, on a stand-in window with pywebview's own
    events: the closing event writes window.json, which the next start
    reads back."""
    from webview.event import Event, EventContainer

    from chess_review import entry

    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path))

    class FakeWindow:
        def __init__(self) -> None:
            self.events = EventContainer()
            for name in ("moved", "resized", "maximized", "minimized", "restored"):
                setattr(self.events, name, Event(self))
            self.events.closing = Event(self, True)
            self.x, self.y, self.width, self.height = 150, 120, 1100, 760

    window = FakeWindow()
    entry._remember_window_state(window, WindowState(width=1280, height=860))
    # The closing event runs its handlers synchronously (should_lock=True),
    # as pywebview's own window does.
    window.events.closing.set()
    assert window_state.load(paths.get_window_state_path()) == WindowState(
        width=1100, height=760, x=150, y=120)
    monkeypatch.setattr(entry, "_screens", lambda: [MAIN])
    assert entry._opening_window_state() == WindowState(width=1100, height=760, x=150, y=120)


def test_events_from_several_threads() -> None:
    import threading

    tracker = WindowTracker(OPENED)
    threads = [threading.Thread(target=tracker.on_moved, args=(i, i)) for i in range(50)]
    threads += [threading.Thread(target=tracker.on_resized, args=(800 + i, 600)) for i in range(50)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    state = tracker.state_at_close(None)
    assert state.height == 600 and 800 <= state.width < 850
