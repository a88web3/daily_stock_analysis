# -*- coding: utf-8 -*-
"""DSA-09: slow-pagination and per-call timeout bounds.

Covers the two remaining unbounded shapes found in review:

* screening snapshot pagination loops (one HTTP timeout per page, no total cap)
* the Eastmoney K-line call hard-coded to 60s, longer than the daily stage budget
"""

from __future__ import annotations

import time

import pytest

from src.services.screening import snapshot as snapshot_mod
from src.services.screening.source_guard import SourceCallTimeout


def test_pagination_budget_stops_a_slow_dripping_source(monkeypatch):
    """A source that keeps returning short pages must stop at the total budget."""
    monkeypatch.setattr(snapshot_mod, "_snapshot_call_timeout_seconds", lambda: 0.25)
    deadline = snapshot_mod._pagination_deadline()
    assert deadline is not None

    pages = 0
    with pytest.raises(SourceCallTimeout):
        while pages < 10_000:
            snapshot_mod._ensure_pagination_budget("sina", pages + 1, deadline)
            pages += 1
            time.sleep(0.05)
    assert pages < 10_000, "pagination loop ran unbounded"
    assert pages >= 1


def test_pagination_budget_disabled_is_a_noop(monkeypatch):
    """When the guard is disabled (0/off) pagination keeps its old behaviour."""
    monkeypatch.setattr(snapshot_mod, "_snapshot_call_timeout_seconds", lambda: None)
    assert snapshot_mod._pagination_deadline() is None
    for page in range(1, 50):
        snapshot_mod._ensure_pagination_budget("em_datacenter", page, None)


def test_sina_pagination_stops_when_budget_spent(monkeypatch):
    """The real _fetch_sina loop must consult the budget on every page."""
    calls = {"n": 0}

    class _Resp:
        def raise_for_status(self):
            return None

        def json(self):
            # Always a full page of 100 rows -> the loop would never end on its own.
            return [{"symbol": f"{i:06d}", "mktcap": "1"} for i in range(100)]

    def fake_get(url, **kwargs):
        calls["n"] += 1
        return _Resp()

    monkeypatch.setattr(snapshot_mod.requests, "get", fake_get)
    # Budget is consumed by simulated latency in the fake HTTP layer, so the
    # assertion does not depend on real wall-clock scheduling jitter.
    monkeypatch.setattr(snapshot_mod, "_snapshot_call_timeout_seconds", lambda: 0.05)
    real_sleep = time.sleep

    def slow_get(url, **kwargs):
        real_sleep(0.02)
        return fake_get(url, **kwargs)

    monkeypatch.setattr(snapshot_mod.requests, "get", slow_get)

    with pytest.raises(SourceCallTimeout):
        snapshot_mod._fetch_sina()
    assert calls["n"] >= 1
    assert calls["n"] < 50, f"sina pagination issued {calls['n']} requests"


def test_efinance_history_timeout_uses_shared_constant():
    """Both K-line call sites must use EFINANCE_CALL_TIMEOUT, not a hard-coded 60s."""
    from data_provider import efinance_fetcher

    assert efinance_fetcher._ef_history_call_timeout() == efinance_fetcher._EF_CALL_TIMEOUT
    assert efinance_fetcher._ef_history_call_timeout() <= 45, (
        "a single Eastmoney call must not exceed the daily stage budget"
    )

    source = (
        __import__("pathlib").Path(efinance_fetcher.__file__).read_text(encoding="utf-8")
    )
    assert "timeout=60" not in source, "hard-coded 60s timeout reintroduced"
    assert source.count("timeout=_ef_history_call_timeout()") == 2
