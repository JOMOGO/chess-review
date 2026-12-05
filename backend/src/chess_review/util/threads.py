"""Run blocking work off the event loop in a daemon thread."""

import asyncio
import threading
from collections.abc import Callable
from typing import Any, TypeVar

T = TypeVar("T")


async def run_in_daemon_thread(fn: Callable[[], T], name: str) -> T:
    """Run blocking ``fn`` in a new daemon thread and await its result.

    Like ``asyncio.to_thread``, the event loop keeps serving requests while
    ``fn`` runs. Unlike it, the thread does not hold up process exit: the
    default executor's worker threads are joined when the process exits, so
    closing the window during a long migration or download would keep an
    invisible process alive until the work finished. A daemon thread simply
    ends with the process. Callers must therefore only run work that is
    safe to cut off: a migration step is one SQLite transaction (rolled back
    if cut off), and a half-written Stockfish download fails verification
    and is fetched again.

    Cancelling the awaiting task does not stop ``fn``; its result is
    dropped.
    """
    loop = asyncio.get_running_loop()
    fut: asyncio.Future[T] = loop.create_future()

    def _deliver(ok: bool, value: Any) -> None:
        if fut.done():  # the awaiting task was cancelled
            return
        if ok:
            fut.set_result(value)
        else:
            fut.set_exception(value)

    def _target() -> None:
        try:
            result: Any = fn()
            ok = True
        except BaseException as e:  # handed to the awaiting task
            result, ok = e, False
        try:
            loop.call_soon_threadsafe(_deliver, ok, result)
        except RuntimeError:
            pass  # loop already closed: the app is shutting down

    threading.Thread(target=_target, name=name, daemon=True).start()
    return await fut
