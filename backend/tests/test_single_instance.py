"""The single-instance lock (a named Windows mutex). Uses its own unique
mutex name, so a Chess Review that happens to be running is not involved."""

import sys
import uuid

import pytest

from chess_review.util import single_instance as si


def test_lock_outcome() -> None:
    assert si.lock_outcome(123, 0) == "acquired"
    assert si.lock_outcome(123, si.ERROR_ALREADY_EXISTS) == "taken"
    assert si.lock_outcome(None, si.ERROR_ACCESS_DENIED) == "taken"
    assert si.lock_outcome(0, si.ERROR_ACCESS_DENIED) == "taken"
    assert si.lock_outcome(None, 87) == "failed"


@pytest.mark.skipif(sys.platform != "win32", reason="named mutexes are Windows-only")
def test_second_lock_is_refused_until_the_first_is_gone() -> None:
    name = f"Local\\ChessReview.Test.{uuid.uuid4().hex}"
    first = si.acquire_instance_lock(name)
    assert first is not None and first.handle is not None
    try:
        assert si.acquire_instance_lock(name) is None
        assert si.acquire_instance_lock(name) is None  # still held
    finally:
        # Closing the handle is what Windows does when a process ends,
        # crashed or not: the next start gets the lock.
        first.release()
    again = si.acquire_instance_lock(name)
    assert again is not None and again.handle is not None
    again.release()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only")
def test_activate_finds_no_window_for_an_unknown_title() -> None:
    assert si.activate_existing_window(f"No such window {uuid.uuid4().hex}") is False


def test_release_twice_is_harmless() -> None:
    lock = si.InstanceLock(None)
    lock.release()
    lock.release()
    assert lock.handle is None
