"""Thread-safe async worker for running background tasks in DearPyGUI applications.

DearPyGUI is not thread-safe — all UI calls must happen on the main thread.
Use AsyncWorker to offload blocking operations (DB queries, network calls) to
background threads, then post UI update callbacks into the queue.

The main render loop must call process_pending() every frame to drain the queue.
"""

import queue
import threading
import time
from collections.abc import Callable, Hashable
from concurrent.futures import Future
from typing import Any


class AsyncWorker:
    """Run database tasks on reusable daemon workers and deliver results to the UI.

    Reserve a separate worker for connection and metadata requests so they can
    start even while every query worker is busy.
    """

    def __init__(self, *, max_workers: int = 5, max_pending: int = 16):
        if max_workers < 1 or max_pending < 1:
            raise ValueError("Worker and pending task limits must be positive")
        self._ui_queue: queue.SimpleQueue = queue.SimpleQueue()
        self._queries: dict[Hashable, tuple[Future[Any], Callable[[], None]]] = {}
        self._control: dict[Hashable, tuple[Future[Any], Callable[[], None]]] = {}
        self._running_queries: set[Hashable] = set()
        self._condition = threading.Condition()
        self._max_workers = max_workers
        self._max_pending = max_pending
        self._started = False
        self._closed = False
        self._active = 0

    @property
    def is_busy(self) -> bool:
        """True if a background task is running or queued."""
        with self._condition:
            return bool(self._active or self._queries or self._control)

    def run_async(
        self,
        task: Callable[[], Any],
        on_done: Callable[[Any], None] | None = None,
        on_error: Callable[[Exception], None] | None = None,
        *,
        control: bool = False,
        key: Hashable | None = None,
    ) -> Future[Any]:
        """Queue a task and deliver its callbacks through process_pending().

        A key can have one running task and one queued task. Resubmitting the
        key replaces its queued task. A full queue reports an error without
        blocking the caller.
        """
        future: Future[Any] = Future()

        def run():
            if not future.set_running_or_notify_cancel():
                return
            try:
                result = task()
            except BaseException as exc:
                if on_error is not None and isinstance(exc, Exception):
                    self.post_ui(lambda e=exc: on_error(e))
                future.set_exception(exc)
            else:
                if on_done is not None:
                    self.post_ui(lambda r=result: on_done(r))
                future.set_result(result)

        pending = self._control if control else self._queries
        key = object() if key is None else key
        with self._condition:
            if self._closed:
                raise RuntimeError("The background worker pool is closed")
            previous = pending.get(key)
            if previous is None and len(pending) >= self._max_pending:
                error = RuntimeError("Too many requests are queued. Try again shortly.")
                if on_error is not None:
                    self.post_ui(lambda: on_error(error))
                future.set_exception(error)
                return future

            pending[key] = (future, run)
            if not self._started:
                self._started = True
                for index in range(self._max_workers):
                    self._start_worker(
                        self._queries,
                        self._running_queries,
                        f"clicky-query-{index + 1}",
                    )
                self._start_worker(self._control, set(), "clicky-connection")
            self._condition.notify_all()

        if previous is not None:
            previous[0].cancel()
        return future

    def _start_worker(self, pending, running, name: str) -> None:
        def work():
            while True:
                with self._condition:
                    while True:
                        if self._closed:
                            return
                        key = next((key for key in pending if key not in running), None)
                        if key is not None:
                            break
                        self._condition.wait()
                    run = pending.pop(key)[1]
                    running.add(key)
                    self._active += 1
                try:
                    run()
                finally:
                    with self._condition:
                        running.remove(key)
                        self._active -= 1
                        self._condition.notify_all()
                    del run

        threading.Thread(target=work, name=name, daemon=True).start()

    def cancel_pending(self, key: Hashable) -> None:
        """Remove a queued query when the tab that submitted it closes."""
        with self._condition:
            job = self._queries.pop(key, None)
        if job is not None:
            job[0].cancel()

    def shutdown(self) -> None:
        """Drop queued work and let any running daemon workers finish."""
        with self._condition:
            self._closed = True
            jobs = [*self._queries.values(), *self._control.values()]
            self._queries.clear()
            self._control.clear()
            self._condition.notify_all()
        for future, _ in jobs:
            future.cancel()

    def post_ui(self, callback: Callable[[], Any]) -> None:
        """Schedule a callback for the next available main-thread frame budget."""
        self._ui_queue.put(callback)

    def process_pending(
        self,
        *,
        time_budget_seconds: float | None = 0.004,
        max_callbacks: int | None = 8,
    ) -> int:
        """Run queued UI callbacks without monopolizing the current render frame.

        A callback is never interrupted. The limits are checked between callbacks,
        so one expensive callback can exceed the target budget but the remaining
        queue will be left for a later frame.
        """
        started_at = time.perf_counter()
        processed = 0

        while max_callbacks is None or processed < max_callbacks:
            try:
                fn = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            fn()
            processed += 1

            if (
                time_budget_seconds is not None
                and time.perf_counter() - started_at >= time_budget_seconds
            ):
                break

        return processed
