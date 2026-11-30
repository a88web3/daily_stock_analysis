# -*- coding: utf-8 -*-
"""DSA-26: 美股复盘数据注入 MarketAnalyzer 的测试（mock 采集器，不触网）。

锁定契约：
- region=us 且采集到数据时，prompt 含「美股复盘数据」区块与关键标的；
- 缺失标的显式标注「数据缺失」，绝不编造；
- 宏观事件/市场广度缺口在数据边界中明示；
- region=cn 时 prompt 完全不含美股区块（A 股路径零改动）；
- 美股用 get_effective_trading_date("us") 锚定交易日。
"""

from __future__ import annotations

from datetime import date
from unittest.mock import MagicMock, patch

import pytest

from data_provider.us_market_review_fetcher import (
    UsMarketReviewData,
    UsReviewItem,
)
from src.market_analyzer import MarketAnalyzer


def _make_us_data() -> UsMarketReviewData:
    data = UsMarketReviewData(trade_date="2026-11-27")
    data.items["SPX"] = UsReviewItem(
        key="SPX", symbol="^GSPC", name="标普500", group="indices",
        status="ok", value=7297.49, prev_close=7182.0, change_pct=1.6, as_of="2026-11-27",
    )
    data.items["NDX"] = UsReviewItem(
        key="NDX", symbol="^NDX", name="纳斯达克100", group="indices",
        status="ok", value=26726.39, prev_close=26046.0, change_pct=2.61, as_of="2026-11-27",
    )
    data.items["TQQQ"] = UsReviewItem(
        key="TQQQ", symbol="TQQQ", name="三倍做多纳指", group="leveraged",
        status="ok", value=48.85, prev_close=45.28, change_pct=7.88, as_of="2026-11-27",
    )
    data.items["DXY"] = UsReviewItem(
        key="DXY", symbol="DX-Y.NYB", name="美元指数", group="macro",
        status="ok", value=104.01, prev_close=103.67, change_pct=0.33, as_of="2026-11-27",
    )
    # 一个缺失标的，验证不编造
    data.items["SMH"] = UsReviewItem(
        key="SMH", symbol="SMH", name="半导体ETF-VanEck", group="tech_semi",
        status="not_supported", error="no_data",
    )
    data.ok_count = 4
    data.missing_count = 1
    return data


def _make_analyzer(region: str) -> MarketAnalyzer:
    analyzer = MarketAnalyzer.__new__(MarketAnalyzer)
    analyzer.region = region
    analyzer._us_review_data = None
    return analyzer


def test_us_review_block_includes_key_symbols():
    analyzer = _make_analyzer("us")
    analyzer._us_review_data = _make_us_data()
    block = analyzer._build_us_review_block("zh")
    assert "美股复盘数据" in block
    assert "SPX" in block and "7297.49" in block
    assert "NDX" in block  # 补的纳斯达克100
    assert "TQQQ" in block
    assert "美元指数" in block


def test_us_review_block_marks_missing_not_fabricated():
    analyzer = _make_analyzer("us")
    analyzer._us_review_data = _make_us_data()
    block = analyzer._build_us_review_block("zh")
    # SMH 无数据 -> 显式标注，且不得出现任何编造数值
    assert "SMH" in block
    assert "数据缺失" in block


def test_us_review_block_states_event_and_breadth_limits():
    analyzer = _make_analyzer("us")
    analyzer._us_review_data = _make_us_data()
    block = analyzer._build_us_review_block("zh")
    assert "数据边界" in block
    assert "FOMC" in block or "CPI" in block
    assert "市场广度" in block or "涨跌家数" in block


def test_us_review_block_english_variant():
    analyzer = _make_analyzer("us")
    analyzer._us_review_data = _make_us_data()
    block = analyzer._build_us_review_block("en")
    assert "US Market Review Data" in block
    assert "unavailable" in block  # SMH missing marker
    assert "Data Limits" in block


def test_cn_region_never_emits_us_block():
    """A 股路径零改动：region=cn 时美股块恒为空串。"""
    analyzer = _make_analyzer("cn")
    analyzer._us_review_data = _make_us_data()  # 即便误置也不得泄漏
    assert analyzer._build_us_review_block("zh") == ""


def test_us_region_without_data_emits_empty():
    analyzer = _make_analyzer("us")
    analyzer._us_review_data = None  # 采集失败降级
    assert analyzer._build_us_review_block("zh") == ""


def test_collect_us_review_data_uses_effective_trading_date(monkeypatch):
    """美股 overview 用 get_effective_trading_date('us') 锚定交易日。

    M-2: 采集预算来自 fetcher 模块的内部常量（默认值），不再从不存在的
    Config 属性 getattr 读取——生产 Config 没有该字段，旧写法会让测试
    （MagicMock 可造任意属性）与生产语义分叉。
    """
    from data_provider.us_market_review_fetcher import US_REVIEW_FETCH_TIMEOUT_SECONDS

    analyzer = MarketAnalyzer.__new__(MarketAnalyzer)
    analyzer.region = "us"
    analyzer._us_review_data = None
    analyzer.config = MagicMock()
    # 故意**不**设置 us_market_review_fetch_timeout_seconds：若实现仍读它，
    # MagicMock 会返回 Mock 对象导致 float() 异常 -> fail-open -> 断言失败。

    fake_data = _make_us_data()
    captured = {}

    class FakeFetcher:
        def __init__(self, *, timeout_seconds=US_REVIEW_FETCH_TIMEOUT_SECONDS):
            captured["timeout"] = timeout_seconds

        def fetch(self, trade_date):
            captured["trade_date"] = trade_date
            return fake_data

    with patch(
        "data_provider.us_market_review_fetcher.UsMarketReviewFetcher", FakeFetcher
    ):
        analyzer._collect_us_review_data("2026-11-27")

    assert analyzer._us_review_data is fake_data
    assert captured["trade_date"] == date(2026, 11, 27)
    assert captured["timeout"] == US_REVIEW_FETCH_TIMEOUT_SECONDS


def test_collect_us_review_data_fail_open_on_exception():
    analyzer = MarketAnalyzer.__new__(MarketAnalyzer)
    analyzer.region = "us"
    analyzer._us_review_data = None
    analyzer.config = MagicMock()

    with patch(
        "data_provider.us_market_review_fetcher.UsMarketReviewFetcher",
        side_effect=RuntimeError("boom"),
    ):
        # 不得抛出，降级为 None
        analyzer._collect_us_review_data("2026-11-27")

    assert analyzer._us_review_data is None


def test_get_market_overview_us_uses_timezone_trading_date(monkeypatch):
    """美股 overview.date 来自 get_effective_trading_date('us')，非执行时刻。"""
    analyzer = MarketAnalyzer.__new__(MarketAnalyzer)
    analyzer.region = "us"
    analyzer._us_review_data = None
    analyzer.profile = MagicMock()
    analyzer.profile.has_market_stats = False
    analyzer.profile.has_sector_rankings = False

    captured = {}
    monkeypatch.setattr(
        "src.market_analyzer.get_effective_trading_date",
        lambda market, **kw: (captured.__setitem__("market", market), date(2026, 11, 27))[1],
    )
    monkeypatch.setattr(analyzer, "_get_main_indices", lambda: [])
    monkeypatch.setattr(analyzer, "_collect_us_review_data", lambda iso: None)

    overview = analyzer.get_market_overview()
    assert overview.date == "2026-11-27"
    assert captured["market"] == "us"
