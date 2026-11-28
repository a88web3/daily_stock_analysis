# -*- coding: utf-8 -*-
"""DSA-20: 同市场多股共享一次大盘复盘，独立个股不被复盘拖死。

Acceptance target from doc/todo.md:
    同市场 3 股最多一次必要复盘，独立个股不被复盘卡住。

Facts verified here:
1. Shared-service dedup: concurrent per-stock loads of the same market/date
   trigger exactly one market-review generation; the others reuse the cache.
2. Bounded wait: when another holder owns the review lock and history never
   materialises, ``get_context`` degrades to ``None`` within the wall-clock cap
   instead of running the full 40-attempt backoff (~200s).
3. The wait loop sleeps at most until the cap (no extra overshoot sleep).
"""

from __future__ import annotations

import threading
import time
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from src.core.market_review import MarketReviewRunResult
from src.services import daily_market_context as dmc
from src.services.daily_market_context import DailyMarketContextService


def _review_result(summary: str = "大盘退潮，高风险，建议观望，仓位上限30%。") -> MarketReviewRunResult:
    return MarketReviewRunResult(
        report=summary,
        market_review_payload={
            "kind": "market_review",
            "region": "cn",
            "sections": [
                {"key": "overview", "title": "概览", "markdown": summary}
            ],
        },
    )


def _history_record(*, created_at: datetime, region: str = "cn") -> SimpleNamespace:
    import json

    payload = {
        "kind": "market_review",
        "region": region,
        "title": "A股大盘复盘",
        "sections": [
            {"key": "overview", "title": "概览", "markdown": "市场退潮，高风险。"}
        ],
        "markdown_report": "市场退潮，高风险。",
    }
    return SimpleNamespace(
        id=7,
        query_id="market-review-q",
        code="MARKET",
        report_type="market_review",
        analysis_summary="市场退潮，高风险。",
        news_content="市场退潮，高风险。",
        raw_result=json.dumps({"raw_response": "raw markdown"}, ensure_ascii=False),
        context_snapshot=json.dumps(
            {"report_kind": "market_review", "market_review_region": region,
             "market_review_payload": payload, "report_language": "zh"},
            ensure_ascii=False,
        ),
        created_at=created_at,
    )


def test_three_stocks_same_market_generate_at_most_one_review():
    """3 concurrent same-market/date loads on one service -> exactly one review."""
    db = MagicMock()
    db.get_analysis_history.return_value = []
    service = DailyMarketContextService(db_manager=db, today_fn=lambda: date(2026, 6, 6))

    calls = []
    barrier = threading.Barrier(3)

    def slow_review(**kwargs):
        calls.append(threading.current_thread().name)
        # Hold long enough that all three threads are inside get_context before
        # the first generation returns.
        time.sleep(0.4)
        return _review_result()

    results: list = []
    results_lock = threading.Lock()

    def worker(stock_index: int):
        barrier.wait(timeout=5)
        ctx = service.get_context(
            region="cn",
            config=SimpleNamespace(report_language="zh"),
            notifier=MagicMock(),
            analyzer=MagicMock(),
            search_service=MagicMock(),
        )
        with results_lock:
            results.append(ctx)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(3)]
    with patch.object(dmc, "run_market_review", side_effect=slow_review):
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)

    assert all(not t.is_alive() for t in threads)
    assert len(results) == 3
    # Acceptance: at most ONE necessary review for the market/date.
    assert len(calls) == 1, f"market review generated {len(calls)} times"
    assert all(ctx is not None and ctx.summary.startswith("大盘退潮") for ctx in results)


def test_lock_wait_is_capped_by_wall_clock():
    """A permanently-held review lock must not park the stock beyond the cap."""
    db = MagicMock()
    db.get_analysis_history.return_value = []
    service = DailyMarketContextService(db_manager=db, today_fn=lambda: date(2026, 6, 6))

    started = time.monotonic()
    with patch.object(dmc, "_MARKET_REVIEW_LOCK_WAIT_MAX_SECONDS", 0.6), \
         patch.object(dmc, "try_acquire_market_review_lock", return_value=None), \
         patch.object(dmc, "run_market_review") as run_review:
        context = service.get_context(
            region="cn",
            config=SimpleNamespace(report_language="zh"),
            notifier=MagicMock(),
            analyzer=MagicMock(),
            search_service=MagicMock(),
        )
    elapsed = time.monotonic() - started

    assert context is None, "must degrade instead of blocking"
    assert elapsed < 5.0, f"wait was not bounded by wall clock ({elapsed:.1f}s)"
    # The waiting stock never triggers a second full review on its own.
    run_review.assert_not_called()


def test_sleep_never_overshoots_remaining_cap():
    """Each wait sleep is clipped to the remaining budget (no 5s tail sleep)."""
    db = MagicMock()
    db.get_analysis_history.return_value = []
    service = DailyMarketContextService(db_manager=db, today_fn=lambda: date(2026, 6, 6))

    slept: list[float] = []
    real_sleep = time.sleep  # captured before patching (dmc.time IS this module)

    def record_sleep(seconds):
        slept.append(seconds)
        # Advance the real clock so the wall-cap check trips on the next poll.
        real_sleep(0.05)

    with patch.object(dmc, "_MARKET_REVIEW_LOCK_WAIT_MAX_SECONDS", 0.3), \
         patch.object(dmc, "try_acquire_market_review_lock", return_value=None), \
         patch.object(dmc.time, "sleep", side_effect=record_sleep):
        context = service.get_context(
            region="cn",
            config=SimpleNamespace(report_language="zh"),
            notifier=MagicMock(),
            analyzer=MagicMock(),
            search_service=MagicMock(),
        )

    assert context is None
    assert slept, "wait loop should have slept"
    assert all(s <= 0.3 + 1e-9 for s in slept), slept


def test_waiting_stock_reuses_history_after_holder_finishes():
    """Once the holder persists the review, the waiting stock reuses it (no 2nd run)."""
    db = MagicMock()
    # attempts: first poll empty, then holder finishes and history appears.
    db.get_analysis_history.side_effect = [
        [],
        [_history_record(created_at=datetime(2026, 6, 6, 9, 30))],
    ]
    service = DailyMarketContextService(db_manager=db, today_fn=lambda: date(2026, 6, 6))

    with patch.object(dmc, "try_acquire_market_review_lock", return_value=None), \
         patch.object(dmc, "run_market_review") as run_review:
        context = service.get_context(
            region="cn",
            config=SimpleNamespace(report_language="zh"),
            notifier=MagicMock(),
            analyzer=MagicMock(),
            search_service=MagicMock(),
        )

    assert context is not None
    assert context.source == "analysis_history"
    run_review.assert_not_called()
