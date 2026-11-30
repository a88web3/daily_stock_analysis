# -*- coding: utf-8 -*-
"""DSA-04: 数据源健康矩阵——熔断证据、冷却与共享上游视图。

验收对应：
- 启用源均有能力级证据（breaker health 替代 runtime_probe_not_performed）
- 持续失败自动冷却（open 状态 -> cooldown_active + 剩余秒数）
- 恢复有限探测（half_open 状态透传）
- 同一上游共享故障视图（efinance/akshare/tushare 同属 eastmoney）
"""

from __future__ import annotations

import time
from types import SimpleNamespace

from data_provider.realtime_types import CircuitBreaker
from src.services.data_capability_service import (
    DataCapabilityService,
    _UPSTREAM_DEFINITIONS,
)


def _service(fetchers=()):
    config = SimpleNamespace()
    return DataCapabilityService(config=config, fetcher_manager=None), list(fetchers)


# ---------------------------------------------------------------------------
# CircuitBreaker.snapshot()
# ---------------------------------------------------------------------------

def test_snapshot_tracks_open_state_and_remaining_cooldown():
    breaker = CircuitBreaker(failure_threshold=2, cooldown_seconds=60.0)
    breaker.record_failure("src_a", "boom")
    # still closed below threshold -> no cooldown countdown
    snap = breaker.snapshot()
    assert snap["src_a"]["state"] == "closed"
    assert snap["src_a"]["failures"] == 1
    assert snap["src_a"]["cooldown_active"] is False

    breaker.record_failure("src_a", "boom again")
    snap = breaker.snapshot()
    assert snap["src_a"]["state"] == "open"
    assert snap["src_a"]["cooldown_active"] is True
    assert 0 < snap["src_a"]["cooldown_remaining_seconds"] <= 60.0


def test_snapshot_reports_half_open_after_cooldown_probe():
    breaker = CircuitBreaker(failure_threshold=1, cooldown_seconds=0.05)
    breaker.record_failure("src_b", "x")
    assert breaker.snapshot()["src_b"]["state"] == "open"
    time.sleep(0.06)
    assert breaker.is_available("src_b") is True  # triggers OPEN->HALF_OPEN
    snap = breaker.snapshot()
    assert snap["src_b"]["state"] == "half_open"
    assert snap["src_b"]["cooldown_active"] is False


def test_snapshot_is_read_only_no_state_transition():
    breaker = CircuitBreaker(failure_threshold=1, cooldown_seconds=0.05)
    breaker.record_failure("src_c", "x")
    time.sleep(0.06)
    first = breaker.snapshot()["src_c"]["state"]
    second = breaker.snapshot()["src_c"]["state"]
    assert first == second == "open"  # snapshot must not flip to half_open


def test_snapshot_does_not_mutate_and_survives_reset():
    breaker = CircuitBreaker(failure_threshold=1, cooldown_seconds=10)
    breaker.record_failure("src_d", "x")
    assert breaker.snapshot().get("src_d") is not None
    breaker.reset("src_d")
    assert "src_d" not in breaker.snapshot()


# ---------------------------------------------------------------------------
# provider capability enrichment
# ---------------------------------------------------------------------------

def _patch_breakers(monkeypatch, realtime=None, chip=None, daily=None):
    import data_provider.realtime_types as rt
    import data_provider.base as base_mod
    import src.services.data_capability_service as svc

    monkeypatch.setattr(
        rt, "get_realtime_circuit_breaker", lambda: realtime or CircuitBreaker(),
    )
    monkeypatch.setattr(rt, "get_chip_circuit_breaker", lambda: chip or CircuitBreaker())
    target = daily or CircuitBreaker()
    monkeypatch.setattr(base_mod.DataFetcherManager, "_daily_source_health", target, raising=False)
    return target


def test_provider_row_carries_breaker_evidence_and_upstreams(monkeypatch):
    realtime = CircuitBreaker(failure_threshold=1, cooldown_seconds=300)
    realtime.record_failure("efinance", "SSL EOF")
    _patch_breakers(monkeypatch, realtime=realtime)

    service, _ = _service()
    providers = service._build_provider_capabilities([])
    row = next(item for item in providers if item["name"] == "efinance")

    assert row["health"]["state"] == "open"
    assert row["health"]["cooldown_active"] is True
    assert row["health"]["cooldown_remaining_seconds"] > 0
    assert row["cooldown"] is True
    assert "breaker_open_cooldown_300.0s" in row["warnings"][0] + "" or any(
        w.startswith("breaker_open_cooldown") for w in row["warnings"]
    )
    assert "eastmoney" in row["upstreams"]


def test_unknown_provider_with_open_breaker_becomes_unavailable(monkeypatch):
    """熔断打开本身就是运行证据：覆盖 runtime_probe_not_performed 的 unknown。"""
    daily = CircuitBreaker(failure_threshold=1, cooldown_seconds=300)
    daily.record_failure("daily_data:cn:BaostockFetcher", "hang")
    _patch_breakers(monkeypatch, daily=daily)

    service, _ = _service()
    providers = service._build_provider_capabilities([])
    row = next(item for item in providers if item["name"] == "baostock")

    assert row["status"] == "unavailable"
    assert "runtime_probe_not_performed" not in row["warnings"]
    assert row["health"]["state"] == "open"


def test_multiple_keys_worst_wins_per_provider(monkeypatch):
    realtime = CircuitBreaker(failure_threshold=1, cooldown_seconds=120)
    realtime.record_failure("akshare_sina", "timeout")   # akshare key 1
    _patch_breakers(monkeypatch, realtime=realtime)

    service, _ = _service()
    row = next(
        item for item in service._build_provider_capabilities([]) if item["name"] == "akshare"
    )
    assert row["health"]["state"] == "open"
    # chip key 独立归属（akshare_chip -> akshare）也应参与合并
    chip = CircuitBreaker(failure_threshold=1, cooldown_seconds=60)
    chip.record_failure("akshare_chip", "502")
    _patch_breakers(monkeypatch, realtime=realtime, chip=chip)
    service2, _ = _service()
    row2 = next(
        item for item in service2._build_provider_capabilities([]) if item["name"] == "akshare"
    )
    assert row2["health"]["failures"] >= 1
    assert row2["health"]["cooldown_active"] is True


def test_no_breaker_evidence_keeps_legacy_shape(monkeypatch):
    _patch_breakers(monkeypatch)
    service, _ = _service()
    providers = service._build_provider_capabilities([])
    tushare = next(item for item in providers if item["name"] == "tushare")
    assert tushare["health"] is None
    assert tushare["cooldown"] in (None, False)
    assert "eastmoney" in tushare["upstreams"]  # 上游归属是静态事实，与状态无关


def test_breaker_collection_fail_open(monkeypatch):
    """熔断读取异常不得拖垮能力矩阵。"""
    import data_provider.realtime_types as rt
    import data_provider.base as base_mod

    def boom():
        raise RuntimeError("breaker unavailable")

    monkeypatch.setattr(rt, "get_realtime_circuit_breaker", boom)
    monkeypatch.setattr(rt, "get_chip_circuit_breaker", boom)
    # daily breaker is class-level shared state; other selected tests may have
    # recorded failures on it. Swap in a pristine breaker so "no evidence"
    # assertions stay hermetic.
    monkeypatch.setattr(base_mod.DataFetcherManager, "_daily_source_health", CircuitBreaker())
    service, _ = _service()
    providers = service._build_provider_capabilities([])
    assert len(providers) > 0
    assert all(item["health"] is None for item in providers)


# ---------------------------------------------------------------------------
# shared upstream view
# ---------------------------------------------------------------------------

def test_upstream_view_groups_eastmoney_providers():
    providers = [
        {"name": "efinance", "status": "unavailable", "health": {"state": "open"}},
        {"name": "akshare", "status": "unavailable", "health": {"state": "open"}},
        {"name": "tushare", "status": "unconfigured", "health": None},
        {"name": "yfinance", "status": "ok", "health": None},
    ]
    view = {item["key"]: item for item in DataCapabilityService._build_upstream_view(providers)}
    east = view["eastmoney"]
    assert east["shared_failure_active"] is True
    assert east["degraded_providers"] == ["akshare", "efinance"]
    yahoo = view["yahoo"]
    assert yahoo["shared_failure_active"] is False
    assert set(view) == set(_UPSTREAM_DEFINITIONS)


def test_single_provider_failure_is_not_shared_failure():
    providers = [
        {"name": "efinance", "status": "unavailable", "health": {"state": "open"}},
        {"name": "akshare", "status": "ok", "health": {"state": "closed"}},
        {"name": "tushare", "status": "ok", "health": {"state": "closed"}},
    ]
    view = {item["key"]: item for item in DataCapabilityService._build_upstream_view(providers)}
    assert view["eastmoney"]["shared_failure_active"] is False
    assert view["eastmoney"]["degraded_providers"] == ["efinance"]


def test_overview_exposes_upstreams_end_to_end(monkeypatch):
    _patch_breakers(monkeypatch)
    service, _ = _service()
    monkeypatch.setattr(service, "_build_priority_views", lambda fetchers: [])
    monkeypatch.setattr(service, "_build_dataset_quality", lambda *a: [])
    monkeypatch.setattr(service, "_build_global_warnings", lambda *a: [])
    overview = service.get_overview()
    assert "upstreams" in overview
    keys = {item["key"] for item in overview["upstreams"]}
    assert {"eastmoney", "sina", "tencent", "yahoo", "futu_opend"} <= keys
