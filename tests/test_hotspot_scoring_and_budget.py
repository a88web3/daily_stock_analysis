# -*- coding: utf-8 -*-
"""DSA-23: 热点题材评分全 100、刷新无界阻塞、成分股覆盖可见性。

真实证据（2026-11-28，半导体暴涨日）：
- ``data/screening/hotspots.json`` 12 条 ``heat_score`` 全为 100.0（涨幅 12.48–15.0%）。
  旧公式 ``50 + change_pct*6 + rank_bonus`` 对任意 change_pct≥6.33% 即截断 100，
  rank 项失去意义，面板零区分度。
- ``GET /api/v1/screening/hotspots?refresh=true`` 实测 60s 不返回（curl 超时）：
  一次刷新串行经过 concept/industry/thin-fallback/enrichment/detail 多个
  ``_source_call_budget``，每个都重置为独立 8s 预算，累加为无界请求。
- 独立实测上游：直连 ``ak.stock_board_concept_cons_em("光通信模块")`` 79.18s 后
  push2.eastmoney.com 返回 502（同花顺/东财成分源当日确实不可用）；
  ``data.eastmoney.com`` 1.0s 正常 —— 两域名独立，8s 预算是刻意的小时延权衡，
  不是 bug；缺口是降级后覆盖率无告警。
"""

from __future__ import annotations

import math
import time
from unittest.mock import MagicMock, patch

import pytest

from src.services.screening.industry import _board_heat_score


# ---------------------------------------------------------------------------
# 1. 热度公式：暴涨日必须有区分度，温和日必须与旧行为一致
# ---------------------------------------------------------------------------

def test_surge_day_heat_scores_are_distinct():
    """12 个 +8.5~15% 的题材不得再全部为 100；应保留排序且互不相同。"""
    surge = [
        (15.0, 49), (14.76, 191), (14.32, 169), (14.32, 235),
        (14.03, 105), (13.55, 78), (12.7, 156), (12.68, 122),
        (12.56, 97), (12.48, 16), (8.9, 447), (8.5, 500),
    ]
    scores = [_board_heat_score(change_pct=c, rank=r) for c, r in surge]

    assert len(set(scores)) >= 10, f"heat lost discrimination: {scores}"
    assert max(scores) < 100.0, "surge day must not saturate at exactly 100"
    assert min(scores) > 80.0, "compression must not collapse real heat"
    # 排序保持：涨幅更高的题材 heat 不低于涨幅更低的（rank 差异可微调）
    by_change = sorted(surge, key=lambda x: -x[0])
    monotone = all(
        _board_heat_score(change_pct=a[0], rank=None)
        >= _board_heat_score(change_pct=b[0], rank=None)
        for a, b in zip(by_change, by_change[1:])
    )
    assert monotone


def test_mild_day_heat_matches_previous_linear_formula():
    """常规涨幅（≤ soft ceiling）必须与旧线性公式逐项相等。"""
    for change_pct in (0.0, 1.0, 2.0, 3.0, -2.0):
        for rank in (None, 3, 5, 12, 60):
            raw = 50.0 + (change_pct or 0.0) * 6.0
            if rank is not None and rank > 0:
                raw += max(0.0, 12.0 - min(rank, 12.0))
            expected = round(max(0.0, min(raw, 100.0)), 4)
            assert _board_heat_score(change_pct=change_pct, rank=rank) == expected, (
                change_pct, rank,
            )


def test_heat_is_bounded_and_monotonic():
    prev = -1.0
    for tenths in range(0, 400):
        change = tenths / 10.0
        value = _board_heat_score(change_pct=change, rank=None)
        assert 0.0 <= value <= 100.0
        assert value >= prev - 1e-9, (change, value, prev)
        prev = value


def test_heat_extreme_asymptotes_below_100():
    """极端涨幅渐近逼近但严格低于 100（不再给出虚假绝对满分）。"""
    assert _board_heat_score(change_pct=50.0, rank=None) < 100.0
    assert _board_heat_score(change_pct=50.0, rank=1) < 100.0
    # 真实极端值允许 round 到 100，但温和-高值必须仍小于 100
    assert _board_heat_score(change_pct=15.0, rank=1) < 100.0


# ---------------------------------------------------------------------------
# 2. 刷新请求必须有整体墙钟上限（此前 60s 无响应）
# ---------------------------------------------------------------------------

def test_hotspot_refresh_budget_default_is_bounded():
    import src.services.screening_service as ss

    assert ss.DSA_SCREENING_HOTSPOT_REFRESH_BUDGET_SECONDS <= 30.0
    assert ss._hotspot_refresh_budget_seconds() == float(
        ss.DSA_SCREENING_HOTSPOT_REFRESH_BUDGET_SECONDS
    )


def test_hotspot_refresh_budget_env_disable(monkeypatch):
    import src.services.screening_service as ss

    monkeypatch.setenv("SCREENING_HOTSPOT_REFRESH_BUDGET_SEC", "off")
    assert ss._hotspot_refresh_budget_seconds() == 0.0


def test_shared_budget_propagates_to_nested_provider_calls():
    """外层设定后，provider 的每次 _source_call_budget 复用同一截止而非各自续期。"""
    import src.services.screening_service as ss

    provider = object.__new__(ss.DsaEastMoneyHotspotProvider)

    with ss.hotspot_shared_budget(0.25):
        t0 = time.monotonic()
        # 模拟一串本应各花 8s 的嵌套调用：预算耗尽后必须立即抛错而不是续期。
        with pytest.raises(TimeoutError):
            for _ in range(200):
                with provider._source_call_budget():
                    remaining = provider._remaining_source_timeout(8.0)
                    assert remaining <= 8.0
                    time.sleep(0.01)
        assert time.monotonic() - t0 < 5.0


def test_refresh_wraps_full_pipeline_in_one_deadline():
    """discover + thin-fallback + enrichment 处于同一 deadline 内。"""
    import src.services.screening_service as ss

    captured = {}

    service = ss.ScreeningService.__new__(ss.ScreeningService)
    service.config = MagicMock()

    def fake_discover(**kwargs):
        captured["deadline_in_discover"] = ss._DSA_HOTSPOT_CALL_DEADLINE.get()
        results = MagicMock()
        results.source_errors = []
        results.provider_used = "akshare"
        results.fallback_used = False
        results.stale = False
        results.stale_age_hours = None
        results.__iter__ = lambda self: iter([])
        return results

    provider = MagicMock(spec=ss.DsaEastMoneyHotspotProvider)
    with (
        patch.object(ss, "_ensure_screening_enabled"),
        patch.object(ss, "_ensure_screening_available_for_use"),
        patch.object(ss, "_resolve_hotspot_provider", return_value=("akshare", provider)),
        patch.object(ss, "_load_screening_hotspot_cache", return_value=None),
        patch.object(ss, "_write_screening_hotspot_cache"),
        patch.object(ss.screening_hotspot, "discover_hotspots", side_effect=fake_discover),
        patch.object(ss, "_hotspot_refresh_budget_seconds", return_value=20.0),
    ):
        # discover 返回非 list 的 mock：items 归一为 []，selected 空，早退缓存分支
        provider.__class__ = ss.DsaEastMoneyHotspotProvider
        service.hotspots(refresh=True, top=3)

    assert captured.get("deadline_in_discover") is not None, (
        "refresh 的 provider 调用必须运行在共享 deadline 内"
    )


def test_expired_shared_budget_fails_provider_calls_fast():
    """预算过期后，任何后续 provider 调用立即 TimeoutError（不再消耗 8s/次）。"""
    import src.services.screening_service as ss

    provider = object.__new__(ss.DsaEastMoneyHotspotProvider)

    with ss.hotspot_shared_budget(0.05):
        time.sleep(0.08)
        started = time.monotonic()
        with pytest.raises(TimeoutError):
            with provider._source_call_budget():
                provider._remaining_source_timeout(8.0)
        assert time.monotonic() - started < 0.5


def test_no_shared_budget_keeps_legacy_per_call_behavior():
    """未启用外层预算时（<=0），provider 恢复各自的 8s 预算（兼容原语义）。"""
    import src.services.screening_service as ss

    provider = object.__new__(ss.DsaEastMoneyHotspotProvider)

    with ss.hotspot_shared_budget(0.0):
        assert ss._DSA_HOTSPOT_CALL_DEADLINE.get() is None
        with provider._source_call_budget(timeout_seconds=5.0):
            assert ss._DSA_HOTSPOT_CALL_DEADLINE.get() is not None
        assert ss._DSA_HOTSPOT_CALL_DEADLINE.get() is None
