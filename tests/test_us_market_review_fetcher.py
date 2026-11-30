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
