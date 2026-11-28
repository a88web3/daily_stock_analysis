# -*- coding: utf-8 -*-
"""DSA-17: 筹码分布调用必须有界（不复用上游直调 ak.stock_cyq_em）。

验收点：
1. ``ak.stock_cyq_em`` 走 ``_akshare_call_with_timeout`` 包装，带超时；
2. 永久阻塞时返回 None 降级，不抛出、不占住 fetcher；
3. 海外 / 港股 / ETF 直接跳过，不计为供应商失败（不发起调用）。
"""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pandas as pd

from data_provider.akshare_fetcher import AkshareFetcher


def _chip_frame() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "日期": ["2026-11-27"],
            "获利比例": [0.58],
            "平均成本": [180.5],
            "90成本-低": [150.0],
            "90成本-高": [210.0],
            "90集中度": [0.12],
            "70成本-低": [165.0],
            "70成本-高": [195.0],
            "70集中度": [0.08],
        }
    )


def _patch_akshare(monkeypatch, chip_api):
    monkeypatch.setitem(sys.modules, "akshare", SimpleNamespace(stock_cyq_em=chip_api))


def test_chip_distribution_uses_timeout_wrapper(monkeypatch) -> None:
    calls = []
    chip_api = object()

    def fake_call(func, *args, timeout=None, call_name="", **kwargs):
        calls.append((func, timeout, call_name, kwargs))
        return _chip_frame()

    _patch_akshare(monkeypatch, chip_api)
    monkeypatch.setattr(
        "data_provider.akshare_fetcher._akshare_call_with_timeout",
        fake_call,
    )

    fetcher = AkshareFetcher(sleep_min=0, sleep_max=0)
    chip = fetcher.get_chip_distribution("300750")

    assert chip is not None
    assert calls == [(chip_api, fetcher._history_call_timeout, "ak.stock_cyq_em", {"symbol": "300750"})]
    assert chip.avg_cost == 180.5


def test_chip_distribution_degrades_on_timeout(monkeypatch) -> None:
    """永久阻塞时必须降级为 None，而不是把异常抛进分析主链路。"""
    chip_api = object()

    def blocking_call(func, *args, timeout=None, call_name="", **kwargs):
        raise TimeoutError(f"{call_name} 调用超过 {timeout:g}s，已放弃等待")

    _patch_akshare(monkeypatch, chip_api)
    monkeypatch.setattr(
        "data_provider.akshare_fetcher._akshare_call_with_timeout",
        blocking_call,
    )

    fetcher = AkshareFetcher(sleep_min=0, sleep_max=0)
    assert fetcher.get_chip_distribution("300750") is None


def test_chip_distribution_skips_unsupported_markets_without_calling(monkeypatch) -> None:
    """海外/ETF 无该能力：直接跳过，不发起调用、不计供应商失败。"""
    called = []

    def boom(*args, **kwargs):  # pragma: no cover - must never be reached
        called.append(args)
        raise AssertionError("unsupported market must not reach ak.stock_cyq_em")

    _patch_akshare(monkeypatch, boom)
    monkeypatch.setattr(
        "data_provider.akshare_fetcher._akshare_call_with_timeout",
        boom,
    )

    fetcher = AkshareFetcher(sleep_min=0, sleep_max=0)
    for code in ("AAPL", "hk00700", "QQQ"):
        assert fetcher.get_chip_distribution(code) is None
    assert called == []
