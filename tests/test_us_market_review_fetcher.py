# -*- coding: utf-8 -*-
"""DSA-26: 美股大盘复盘数据采集器测试（mock yfinance，不触网）。

锁定契约：
- 一次批量下载覆盖全部符号；返回按分组组织的带质量四元组的数据；
- 晚于目标交易日的 bar 被过滤（不把“今天”当复盘日，不编造目标日数值）；
- 单符号缺数据 → not_supported（不 raise、不污染其他符号）；
- 批量下载失败 → 全量 error + limitation，整体 fail-open；
- 宏观事件/市场广度缺口显式标注。
"""

from __future__ import annotations

from datetime import date
from unittest.mock import patch

import pandas as pd
import pytest

from data_provider import us_market_review_fetcher as usm
from data_provider.us_market_review_fetcher import (
    US_REVIEW_GROUPS,
    UsMarketReviewFetcher,
    _all_symbols,
)


def _batch_frame(rows: dict[str, list[tuple[str, float]]]) -> pd.DataFrame:
    """Build a yfinance-style column-grouped Close frame from {symbol: [(date, close)]}."""
    closes = {}
    for symbol, points in rows.items():
        idx = pd.to_datetime([p[0] for p in points])
        closes[symbol] = pd.Series([p[1] for p in points], index=idx, name=symbol)
    close_df = pd.DataFrame(closes)
    # yfinance group_by="column" -> MultiIndex columns (field, symbol)
    close_df.columns = pd.MultiIndex.from_tuples([("Close", s) for s in close_df.columns])
    return close_df


def test_all_symbols_deduped_and_cover_groups():
    flat = _all_symbols()
    # 每个分组的 key 都在 flat 中，且符号去重后数量 <= key 数
    assert set(flat) == {k for table in US_REVIEW_GROUPS.values() for k in table}
    symbols = [spec[0] for _, spec in flat.values()]
    assert len(symbols) == len(set(symbols))
    # 关键标的在覆盖范围内
    for k in ("SPX", "NDX", "VIX", "TQQQ", "SOXL", "DXY", "US10Y", "GOLD", "WTI", "XLK"):
        assert k in flat


def test_fetch_ok_groups_and_values():
    target = date(2026, 11, 27)
    # 只造少数符号，其余自然 not_supported
    frame = _batch_frame({
        "^GSPC": [("2026-11-26", 7180.0), ("2026-11-27", 7297.49)],
        "^NDX": [("2026-11-26", 26000.0), ("2026-11-27", 26726.39)],
        "^VIX": [("2026-11-26", 26.8), ("2026-11-27", 23.81)],
    })
    fetcher = UsMarketReviewFetcher(timeout_seconds=5.0)
    with patch.object(usm, "_batch_download", return_value=frame):
        data = fetcher.fetch(target)

    spx = data.items["SPX"]
    assert spx.status == "ok"
    assert spx.value == pytest.approx(7297.49, abs=0.01)
    assert spx.change_pct == pytest.approx(1.64, abs=0.05)
    assert spx.as_of == "2026-11-27"
    assert spx.group == "indices"
    # 未提供数据的符号必须 not_supported，且不 raise
    assert data.items["SOXL"].status == "not_supported"
    assert data.missing_count > 0
    assert data.ok_count == 3


def test_future_bars_are_filtered_to_target_date():
    """晚于目标日的 bar 不得冒充目标日数据（数据正确性核心）。"""
    target = date(2026, 11, 27)
    frame = _batch_frame({
        # 目标是 11-27，但喂入到 11-30（模拟实时拉到了“今天”）
        "^GSPC": [
            ("2026-11-26", 7180.0),
            ("2026-11-27", 7297.49),
            ("2026-11-28", 9999.0),
            ("2026-11-30", 12345.0),
        ],
    })
    fetcher = UsMarketReviewFetcher(timeout_seconds=5.0)
    with patch.object(usm, "_batch_download", return_value=frame):
        data = fetcher.fetch(target)

    spx = data.items["SPX"]
    assert spx.status == "ok"
    # 选中的必须是 11-27 的收盘，而非 11-28/11-30 的未来值
    assert spx.value == pytest.approx(7297.49, abs=0.01)
    assert spx.as_of == "2026-11-27"


def test_only_future_bars_yields_not_supported():
    """窗口内全是晚于目标日的 bar → 无目标对齐数据 → not_supported。"""
    target = date(2026, 11, 25)
    frame = _batch_frame({"^GSPC": [("2026-11-27", 7297.49), ("2026-11-28", 7300.0)]})
    fetcher = UsMarketReviewFetcher(timeout_seconds=5.0)
    with patch.object(usm, "_batch_download", return_value=frame):
        data = fetcher.fetch(target)
    assert data.items["SPX"].status == "not_supported"


def test_earlier_session_bar_is_stale_and_counted():
    """M-1 方案2：目标日无 bar（如周末/节假日）时允许回退到上一交易日，
    但 stale 必须精确表示「不是目标日」，且计入 stale_count 供 prompt 汇总。"""
    # 目标日 2026-11-28 是周六，最近的真实收盘是 11-27（周五）。
    target = date(2026, 11, 28)
    frame = _batch_frame({
        "^GSPC": [("2026-11-26", 7180.0), ("2026-11-27", 7297.49)],
        "^VIX": [("2026-11-26", 26.8), ("2026-11-27", 23.81)],
    })
    fetcher = UsMarketReviewFetcher(timeout_seconds=5.0)
    with patch.object(usm, "_batch_download", return_value=frame):
        data = fetcher.fetch(target)

    spx = data.items["SPX"]
    assert spx.status == "ok"
    assert spx.value == pytest.approx(7297.49, abs=0.01)
    # 关键：仍保留真实日期，绝不伪装成 11-28 的收盘
    assert spx.as_of == "2026-11-27"
    assert spx.stale is True
    assert data.ok_count == 2
    assert data.stale_count == 2
    assert data.to_safe_dict()["stale_count"] == 2


def test_stale_is_exact_target_match_not_a_grace_window():
    """旧实现有 4 天宽限期（age > stale_days 才算 stale），会让「1 天前的 bar」
    冒充目标日数据。新语义：as_of != target 一律 stale，哪怕只差 1 天。"""
    target = date(2026, 11, 27)
    frame = _batch_frame({
        "^GSPC": [("2026-11-25", 7150.0), ("2026-11-26", 7180.0)],
        "^NDX": [("2026-11-26", 26000.0), ("2026-11-27", 26726.39)],
    })
    fetcher = UsMarketReviewFetcher(timeout_seconds=5.0)
    with patch.object(usm, "_batch_download", return_value=frame):
        data = fetcher.fetch(target)

    # 只有 11-26 的 bar：差 1 天，旧实现会认为「新鲜」，新实现必须标 stale。
    assert data.items["SPX"].stale is True
    assert data.items["SPX"].as_of == "2026-11-26"
    # 真正对齐目标日的标的不得被误标
    assert data.items["NDX"].stale is False
    assert data.items["NDX"].as_of == "2026-11-27"
    assert data.stale_count == 1


def test_aligned_bar_is_not_stale():
    """回归保护：正常交易日全部对齐时 stale_count 必须为 0，prompt 不出现降级标注。"""
    target = date(2026, 11, 27)
    frame = _batch_frame({"^GSPC": [("2026-11-26", 7180.0), ("2026-11-27", 7297.49)]})
    fetcher = UsMarketReviewFetcher(timeout_seconds=5.0)
    with patch.object(usm, "_batch_download", return_value=frame):
        data = fetcher.fetch(target)
    assert data.items["SPX"].stale is False
    assert data.stale_count == 0


def test_batch_download_failure_is_fail_open():
    target = date(2026, 11, 27)
    fetcher = UsMarketReviewFetcher(timeout_seconds=5.0)
    with patch.object(usm, "_batch_download", side_effect=RuntimeError("network down")):
        data = fetcher.fetch(target)
    # 所有符号 error，但不抛异常；limitation 标注
    assert all(item.status == "error" for item in data.items.values())
    assert "us_batch_download_failed" in data.limitations
    assert data.ok_count == 0


def test_batch_download_none_marks_all_error():
    target = date(2026, 11, 27)
    fetcher = UsMarketReviewFetcher(timeout_seconds=5.0)
    with patch.object(usm, "_batch_download", return_value=None):
        data = fetcher.fetch(target)
    assert all(item.status == "error" for item in data.items.values())
    assert any("batch" in lim or "download" in lim for lim in data.limitations)


def test_macro_and_breadth_gaps_are_annotated_not_fabricated():
    """美联储/CPI/PCE/就业 与 市场广度 无行情源 → 显式 limitation，不编造。"""
    target = date(2026, 11, 27)
    fetcher = UsMarketReviewFetcher(timeout_seconds=5.0)
    with patch.object(usm, "_batch_download", return_value=_batch_frame({"^GSPC": [("2026-11-27", 7297.49)]})):
        data = fetcher.fetch(target)
    joined = " ".join(data.limitations)
    assert "fed_policy" in joined or "CPI" in joined or "cpi" in joined
    assert "广度" in joined or "breadth" in joined


def test_to_safe_dict_is_json_shaped_by_group():
    target = date(2026, 11, 27)
    fetcher = UsMarketReviewFetcher(timeout_seconds=5.0)
    with patch.object(usm, "_batch_download", return_value=_batch_frame({"^GSPC": [("2026-11-27", 7297.49)]})):
        data = fetcher.fetch(target)
    safe = data.to_safe_dict()
    assert safe["trade_date"] == "2026-11-27"
    assert "groups" in safe
    assert set(safe["groups"]) == set(US_REVIEW_GROUPS)
    assert any(g["status"] == "ok" for g in safe["groups"]["indices"])
    # 每个 item 暴露质量字段
    item = safe["groups"]["indices"][0]
    for field in ("status", "value", "change_pct", "as_of", "stale", "error"):
        assert field in item


def test_timeout_budget_marks_remaining_symbols():
    """预算耗尽时 _batch_download 返回 None，符号标 error 而非永久阻塞。"""
    target = date(2026, 11, 27)
    fetcher = UsMarketReviewFetcher(timeout_seconds=0.0)  # 立即超时
    with patch.object(usm, "_batch_download", return_value=None) as bd:
        data = fetcher.fetch(target)
    assert bd.called
    assert all(item.status == "error" for item in data.items.values())


# ---- H-2: the budget must actually bound the yfinance network call ----


def test_batch_download_passes_remaining_budget_to_yfinance():
    """H-2: 剩余预算必须传给 yf.download(timeout=)，而不是只做前置检查。"""
    captured: dict = {}

    def _fake_download(symbols, **kwargs):
        captured["symbols"] = symbols
        captured["kwargs"] = kwargs
        return _batch_frame({"^GSPC": [("2026-11-27", 100.0)]})

    with patch("yfinance.download", _fake_download), patch.object(
        usm, "_download_supports_timeout", return_value=True
    ), patch.object(usm, "_bounded_session", return_value=None):
        usm._batch_download(["^GSPC"], deadline=usm.time.monotonic() + 12.0)

    assert "timeout" in captured["kwargs"], "yf.download 未收到 timeout 参数"
    assert 0 < captured["kwargs"]["timeout"] <= 12.0


def test_batch_download_raises_budget_exhausted_when_deadline_passed():
    """H-2: 预算已耗尽时不应发起网络请求，而是抛可分类的 DownloadBudgetExhausted。"""
    with patch("yfinance.download") as download:
        with pytest.raises(usm.DownloadBudgetExhausted):
            usm._batch_download(["^GSPC"], deadline=usm.time.monotonic() - 1.0)
    download.assert_not_called()


def test_batch_download_timeout_is_classified_as_timeout():
    """H-2: 网络超时 → error=timeout + 专属 limitation，不与 no_data 混淆。"""
    target = date(2026, 11, 27)
    fetcher = UsMarketReviewFetcher(timeout_seconds=5.0)
    with patch.object(usm, "_batch_download", side_effect=usm.DownloadBudgetExhausted("timed out")):
        data = fetcher.fetch(target)

    assert all(item.status == "error" and item.error == "timeout" for item in data.items.values())
    assert "us_batch_download_timeout" in data.limitations
    assert "us_batch_download_failed" not in data.limitations


def test_batch_download_respects_wall_clock_with_blocking_transport():
    """H-2: 底层阻塞时，真实网络路径在预算内返回（不无限等待）。"""
    import time as _time

    def _slow_download(symbols, **kwargs):
        # 模拟底层 HTTP 遵守 timeout：睡到 timeout 后抛超时
        _time.sleep(kwargs.get("timeout", 0.5))
        raise TimeoutError("read timed out")

    started = _time.monotonic()
    with patch("yfinance.download", _slow_download), patch.object(
        usm, "_download_supports_timeout", return_value=True
    ), patch.object(usm, "_bounded_session", return_value=None):
        with pytest.raises(usm.DownloadBudgetExhausted):
            usm._batch_download(["^GSPC"], deadline=_time.monotonic() + 0.6)
    elapsed = _time.monotonic() - started
    assert elapsed < 3.0, f"预算未生效，耗时 {elapsed:.2f}s"
