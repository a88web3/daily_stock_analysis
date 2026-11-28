# -*- coding: utf-8 -*-
"""DSA-18: 大盘数据阶段（指数）必须有界，首源挂起不得拖死整阶段。

验收点：
1. ``ak.stock_zh_index_spot_sina`` 走 ``_akshare_call_with_timeout`` 包装；
2. 首源挂起（超时）后 manager 继续尝试下一个 provider，最终仍有明确终态；
3. 全部来源失败时返回空列表而非抛异常（部分数据可标注缺口）。
"""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pandas as pd

from data_provider.akshare_fetcher import AkshareFetcher
from data_provider.base import DataFetcherManager


def _index_frame() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "代码": ["sh000001", "sz399001"],
            "名称": ["上证指数", "深证成指"],
            "最新价": [3200.0, 10500.0],
            "昨收": [3150.0, 10400.0],
            "最高": [3220.0, 10550.0],
            "最低": [3140.0, 10380.0],
            "涨跌额": [50.0, 100.0],
            "涨跌幅": [1.59, 0.96],
            "今开": [3160.0, 10420.0],
            "成交量": [1.0e8, 2.0e8],
            "成交额": [1.0e11, 2.0e11],
        }
    )


def test_sina_index_spot_uses_timeout_wrapper(monkeypatch) -> None:
    calls = []
    sina_api = object()

    def fake_call(func, *args, timeout=None, call_name="", **kwargs):
        calls.append((func, timeout, call_name))
        return _index_frame()

    monkeypatch.setitem(sys.modules, "akshare", SimpleNamespace(stock_zh_index_spot_sina=sina_api))
    monkeypatch.setattr(
        "data_provider.akshare_fetcher._akshare_call_with_timeout", fake_call
    )

    fetcher = AkshareFetcher(sleep_min=0, sleep_max=0)
    result = fetcher.get_main_indices(region="cn")

    assert calls == [(sina_api, fetcher._history_call_timeout, "ak.stock_zh_index_spot_sina")]
    assert result is not None and result[0]["code"] == "sh000001"


def test_index_stage_survives_hanging_primary_source(monkeypatch) -> None:
    """首源挂起时，manager 必须继续 fallback 并返回可用数据。"""

    def hanging_call(func, *args, timeout=None, call_name="", **kwargs):
        raise TimeoutError(f"{call_name} 调用超过 {timeout:g}s，已放弃等待")

    monkeypatch.setitem(
        sys.modules, "akshare", SimpleNamespace(stock_zh_index_spot_sina=object())
    )
    monkeypatch.setattr(
        "data_provider.akshare_fetcher._akshare_call_with_timeout", hanging_call
    )

    hanging_fetcher = AkshareFetcher(sleep_min=0, sleep_max=0)
    backup_fetcher = SimpleNamespace(
        name="BackupFetcher",
        priority=99,
        get_main_indices=lambda region="cn": [
            {"code": "sh000001", "name": "上证指数", "current": 3200.0, "change_pct": 1.59}
        ],
    )

    manager = DataFetcherManager(fetchers=[hanging_fetcher, backup_fetcher])
    data = manager.get_main_indices(region="cn")

    assert data, "fallback provider must still deliver index data"
    assert data[0]["code"] == "sh000001"


def test_index_stage_returns_empty_when_all_sources_fail(monkeypatch) -> None:
    """全失败返回空列表：调用方可据此标注缺口，而不是整阶段抛错。"""

    def hanging_call(func, *args, timeout=None, call_name="", **kwargs):
        raise TimeoutError("timeout")

    monkeypatch.setitem(
        sys.modules, "akshare", SimpleNamespace(stock_zh_index_spot_sina=object())
    )
    monkeypatch.setattr(
        "data_provider.akshare_fetcher._akshare_call_with_timeout", hanging_call
    )

    def broken(region="cn"):
        raise RuntimeError("provider down")

    primary = AkshareFetcher(sleep_min=0, sleep_max=0)
    backup = SimpleNamespace(name="BrokenFetcher", priority=99, get_main_indices=broken)

    manager = DataFetcherManager(fetchers=[primary, backup])
    assert manager.get_main_indices(region="cn") == []
