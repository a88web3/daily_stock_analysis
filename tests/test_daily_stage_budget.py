# -*- coding: utf-8 -*-
"""DSA-09: cumulative request budget and lock-wait isolation for data stages.

Scope: one ``get_daily_data`` / ``get_realtime_quote`` call must finish within a
bounded time even when a provider hangs, rate-limits, returns empty JSON or when
a fetcher lock is held by an abandoned call. These tests use fake fetchers only
(no network), and assert real elapsed time rather than simulated clocks where
the point is boundedness.
"""

from __future__ import annotations

import threading
import time
from unittest.mock import MagicMock

import pandas as pd
import pytest

from data_provider import base as base_mod
from data_provider.base import (
    DataFetchError,
    DataFetcherManager,
    StageBudgetExceeded,
    get_stage_budget_seconds,
    set_stage_budget_seconds,
    stage_deadline,
)


@pytest.fixture(autouse=True)
def restore_stage_budgets():
    """Every test starts and ends with the production defaults."""
    set_stage_budget_seconds("daily_data", None)
    set_stage_budget_seconds("realtime_quote", None)
    try:
        yield
    finally:
        set_stage_budget_seconds("daily_data", None)
        set_stage_budget_seconds("realtime_quote", None)


def _make_manager(fetchers):
    manager = DataFetcherManager.__new__(DataFetcherManager)
    manager._fetchers = list(fetchers)
    manager._ensure_concurrency_guards()
    manager._is_fetcher_available = lambda fetcher, capability="": True
    manager._filter_fetchers_by_capability = lambda f, capability="": list(f)
    manager._filter_daily_fetchers_for_market = lambda f, market: list(f)
    return manager


class _Fetcher:
    """Minimal fetcher exposing a daily-data call that the test controls."""

    def __init__(self, name, *, behavior=None, priority=1):
        self.name = name
        self.priority = priority
        self.calls = 0
        self._behavior = behavior

    def is_available(self, capability=""):
        return True

    def get_daily_data(self, stock_code, start_date=None, end_date=None, days=30):
        self.calls += 1
        if self._behavior is not None:
            return self._behavior(stock_code)
        raise AssertionError(f"{self.name} should not have been called")


def test_default_budgets_match_documented_targets():
    """Acceptance text: single stock daily + quote stage should be bounded (~45s)."""
    assert get_stage_budget_seconds("daily_data") == 45.0
    assert get_stage_budget_seconds("realtime_quote") == 30.0


def test_budget_zero_disables_guard(monkeypatch):
    """0/off keeps the upstream 'no budget' semantics."""
    monkeypatch.setenv("DAILY_STAGE_BUDGET_SECONDS", "off")
    assert base_mod._read_stage_budget_env("DAILY_STAGE_BUDGET_SECONDS", 45.0) == 0.0
    set_stage_budget_seconds("daily_data", 0)
    assert stage_deadline("daily_data") is None


def test_hung_fetcher_lock_cannot_park_a_daily_request():
    """A fetcher lock left held by an abandoned call must not block a new request.

    Reproduces the Web/queue case: no StockCancellationToken is installed, so
    the pre-DSA-09 code fell into ``with lock:`` and waited forever. The hung
    fetcher holds its own lock while blocking, and the budget must abort the wait.
    """
    set_stage_budget_seconds("daily_data", 0.3)
    hang = threading.Event()
    lock_grabbed = threading.Event()

    class _LockHog(_Fetcher):
        def get_daily_data(self, stock_code, start_date=None, end_date=None, days=30):
            self.calls += 1
            raise AssertionError  # pragma: no cover - never reached

    hog = _LockHog("HungFetcher")
    manager = _make_manager([hog])
    fetcher_lock = threading.RLock()
    manager._get_fetcher_call_lock = lambda _fetcher: fetcher_lock

    def hold_lock_forever():
        fetcher_lock.acquire()
        lock_grabbed.set()
        hang.wait(30)  # simulate a provider call that never returns
        fetcher_lock.release()

    holder = threading.Thread(target=hold_lock_forever, daemon=True)
    holder.start()
    try:
        assert lock_grabbed.wait(2)
        started = time.monotonic()
        with pytest.raises(DataFetchError) as excinfo:
            manager.get_daily_data("600519", days=30)
        elapsed = time.monotonic() - started
    finally:
        hang.set()
        holder.join(timeout=5)

    # budget 0.3s + 5s grace; anything near the 30s hold means the guard failed.
    assert elapsed < 8.0, f"lock wait was not bounded (took {elapsed:.1f}s)"
    assert "StageBudgetExceeded" in str(excinfo.value)
    assert hog.calls == 0


def test_budget_stops_fallback_chain_after_exhaustion():
    """Once the budget is spent, later sources are not attempted."""
    set_stage_budget_seconds("daily_data", 0.05)

    def slow_failure(code):
        time.sleep(0.12)
        raise ConnectionError("SSL EOF")

    first = _Fetcher("FirstFetcher", behavior=slow_failure, priority=1)
    second = _Fetcher("SecondFetcher", priority=2)
    manager = _make_manager([first, second])

    with pytest.raises(DataFetchError):
        manager.get_daily_data("600519", days=30)

    assert first.calls == 1
    # The budget expired during the first attempt, so the second was skipped.
    assert second.calls == 0


def test_fallback_still_works_within_budget():
    """The budget must not break normal failover (empty -> next source wins)."""
    set_stage_budget_seconds("daily_data", 5.0)
    empty = _Fetcher("EmptyFetcher", behavior=lambda code: pd.DataFrame(), priority=1)
    good = _Fetcher(
        "GoodFetcher",
        behavior=lambda code: pd.DataFrame({"date": ["2026-11-27"], "close": [1.0]}),
        priority=2,
    )
    manager = _make_manager([empty, good])

    df, source = manager.get_daily_data("600519", days=30)

    assert source == "GoodFetcher"
    assert not df.empty
    assert empty.calls == 1 and good.calls == 1


def test_rate_limited_and_empty_json_are_bounded():
    """429 / empty JSON style failures must be classified and bounded, not hang."""

    def rate_limited(code):
        raise RuntimeError("429 Too Many Requests")

    def empty_json(code):
        raise ValueError("Expecting value: line 1 column 1 (char 0)")

    first = _Fetcher("RateLimited", behavior=rate_limited, priority=1)
    second = _Fetcher("EmptyJson", behavior=empty_json, priority=2)
    manager = _make_manager([first, second])

    started = time.monotonic()
    with pytest.raises(DataFetchError) as excinfo:
        manager.get_daily_data("600519", days=30)
    elapsed = time.monotonic() - started

    assert elapsed < 2.0
    assert "429" in str(excinfo.value)
    assert first.calls == 1 and second.calls == 1


def test_lock_wait_is_bounded_without_stock_cancellation_token():
    """The Web/queue path has no StockCancellationToken: the lock wait must still end."""
    manager = DataFetcherManager.__new__(DataFetcherManager)
    manager._ensure_concurrency_guards()
    lock = threading.RLock()
    held = threading.Event()
    manager._get_fetcher_call_lock = lambda _fetcher: (held.set(), lock)[1]

    fetcher = MagicMock()
    fetcher.name = "LockedFetcher"

    result = {}

    def contend():
        try:
            manager._call_fetcher_method(
                fetcher,
                "get_daily_data",
                lock_deadline=time.monotonic() + 0.2,
            )
        except StageBudgetExceeded as exc:
            result["error"] = exc

    with lock:
        worker = threading.Thread(target=contend, daemon=True)
        worker.start()
        assert held.wait(2)
        worker.join(timeout=5)

    assert not worker.is_alive(), "lock wait did not respect lock_deadline"
    assert isinstance(result.get("error"), StageBudgetExceeded)
    fetcher.get_daily_data.assert_not_called()


def test_lock_wait_succeeds_once_released():
    """A lock held only briefly must not be treated as a budget failure."""
    manager = DataFetcherManager.__new__(DataFetcherManager)
    manager._ensure_concurrency_guards()
    lock = threading.RLock()
    manager._get_fetcher_call_lock = lambda _fetcher: lock

    fetcher = MagicMock()
    fetcher.name = "BusyFetcher"
    fetcher.get_daily_data.return_value = "payload"

    # The holder thread must acquire *after* the caller has released it: an RLock
    # only supports release by the owning thread, so the hand-off is scripted.
    release_now = threading.Event()
    holder_ready = threading.Event()

    def hold_briefly():
        lock.acquire()
        holder_ready.set()
        release_now.wait(5)
        lock.release()

    holder = threading.Thread(target=hold_briefly, daemon=True)
    holder.start()
    assert holder_ready.wait(2)
    timer = threading.Timer(0.1, release_now.set)
    timer.start()
    try:
        value = manager._call_fetcher_method(
            fetcher,
            "get_daily_data",
            lock_deadline=time.monotonic() + 3.0,
        )
    finally:
        release_now.set()
        timer.cancel()
        holder.join(timeout=2)

    assert value == "payload"
    fetcher.get_daily_data.assert_called_once()


def test_realtime_stage_budget_is_separate_from_daily():
    """Quote stage has its own budget so a slow daily fetch cannot starve quotes."""
    assert get_stage_budget_seconds("daily_data") != get_stage_budget_seconds("realtime_quote")
    set_stage_budget_seconds("realtime_quote", 0.25)
    assert get_stage_budget_seconds("daily_data") == 45.0
