"""Tests for frame-budgeted main-thread callback processing."""

from threading import Event, get_ident
from unittest.mock import Mock, patch

import pytest

from async_worker import AsyncWorker


def test_process_pending_respects_callback_limit():
    worker = AsyncWorker()
    calls = []
    for value in range(3):
        worker.post_ui(lambda value=value: calls.append(value))

    processed = worker.process_pending(time_budget_seconds=None, max_callbacks=2)

    assert processed == 2
    assert calls == [0, 1]
    assert worker.process_pending(time_budget_seconds=None, max_callbacks=None) == 1
    assert calls == [0, 1, 2]


def test_process_pending_yields_after_time_budget():
    worker = AsyncWorker()
    calls = []
    worker.post_ui(lambda: calls.append("first"))
    worker.post_ui(lambda: calls.append("second"))

    with patch("async_worker.time.perf_counter", side_effect=[10.0, 10.005]):
        processed = worker.process_pending(
            time_budget_seconds=0.004,
            max_callbacks=None,
        )

    assert processed == 1
    assert calls == ["first"]
    assert worker.process_pending(time_budget_seconds=None, max_callbacks=None) == 1
    assert calls == ["first", "second"]


@pytest.fixture
def worker():
    pool = AsyncWorker(max_workers=2, max_pending=2)
    try:
        yield pool
    finally:
        pool.shutdown()


def test_background_result_is_delivered_through_ui_queue(worker):
    results = []

    future = worker.run_async(task=lambda: 42, on_done=results.append)
    assert future.result(timeout=2) == 42

    assert results == []
    assert worker.process_pending(time_budget_seconds=None, max_callbacks=None) == 1
    assert results == [42]


def test_query_saturation_leaves_a_worker_for_metadata(worker):
    first_started, second_started, release = Event(), Event(), Event()

    def block(started):
        started.set()
        assert release.wait(3)
        return get_ident()

    first = worker.run_async(lambda: block(first_started))
    second = worker.run_async(lambda: block(second_started))
    try:
        assert first_started.wait(2) and second_started.wait(2)
        queued = worker.run_async(get_ident)
        abandoned = worker.run_async(Mock(side_effect=AssertionError), key="closed-tab")
        on_error = Mock()
        rejected = worker.run_async(Mock(side_effect=AssertionError), on_error=on_error)

        with pytest.raises(RuntimeError, match="Too many requests"):
            rejected.result(timeout=2)
        on_error.assert_not_called()
        worker.process_pending()
        on_error.assert_called_once()
        worker.cancel_pending("closed-tab")
        assert abandoned.cancelled()
        assert (
            worker.run_async(lambda: "tables", control=True).result(timeout=2)
            == "tables"
        )
        assert not queued.running() and not queued.done()
    finally:
        release.set()

    thread_ids = {first.result(timeout=2), second.result(timeout=2)}
    assert len(thread_ids) == 2
    assert queued.result(timeout=2) in thread_ids


def test_explorer_keeps_only_the_latest_pending_refresh_for_a_tab(worker):
    started, release = Event(), Event()

    def slow_refresh():
        started.set()
        assert release.wait(3)

    first = worker.run_async(slow_refresh, key="explorer-one")
    try:
        assert started.wait(2)
        obsolete = worker.run_async(
            Mock(side_effect=AssertionError), key="explorer-one"
        )
        latest = worker.run_async(lambda: "latest", key="explorer-one")
        other_tab = worker.run_async(lambda: "other tab", key="explorer-two")
        assert other_tab.result(timeout=2) == "other tab"
        assert obsolete.cancelled()
        assert not latest.running() and not latest.done()
    finally:
        release.set()

    first.result(timeout=2)
    assert latest.result(timeout=2) == "latest"


def test_shutdown_drops_queued_work_and_does_not_wait_for_active_requests(worker):
    started, release = Event(), Event()

    def slow_query():
        started.set()
        assert release.wait(3)

    running = worker.run_async(slow_query, key="query")
    try:
        assert started.wait(2)
        queued = worker.run_async(Mock(side_effect=AssertionError), key="query")
        worker.shutdown()
        assert queued.cancelled()
        assert running.running()
    finally:
        release.set()

    running.result(timeout=2)
