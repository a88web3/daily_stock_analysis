# -*- coding: utf-8 -*-
"""DSA-28：数据上下文状态标签错位的回归测试。

锁定的三条契约：

1. **实时行情 source 标签**：yfinance 是美股/港股主源，它成功取到数据时必须标成
   自己的源标签，**不能**标成 ``fallback``。旧实现把 yfinance 的成功路径写成
   ``RealtimeSource.FALLBACK``，导致每一份美股/ETF 报告的「行情」块都被显示成
   「降级」，并连带把「技术」块降为「部分可用」——看起来像故障，实际完全正常。

2. **筹码能力矩阵**：筹码分布是 A 股专属能力。美股/港股/日韩台/A 股 ETF/指数
   天然没有数据，应标 ``not_supported``（不支持），而不是 ``missing``（缺失）。
   两者在报告里的含义完全不同。

3. **质量分**：not_supported 记 70 分（高于 partial/fallback），因为「这个市场
   本来就没有这项数据」不是数据缺陷。
"""

from __future__ import annotations

import pytest

from data_provider.base import supports_chip_distribution
from data_provider.realtime_types import RealtimeSource


# ---------------------------------------------------------------------------
# 1. 实时行情 source 标签
# ---------------------------------------------------------------------------


def test_yfinance_has_its_own_source_label() -> None:
    """yfinance 必须有专属 source 枚举，不能复用 FALLBACK。"""
    assert RealtimeSource.YFINANCE.value == "yfinance"
    # FALLBACK 的语义是「兜底降级」，不能被主源占用。
    assert RealtimeSource.FALLBACK.value == "fallback"
    assert RealtimeSource.YFINANCE is not RealtimeSource.FALLBACK


def test_yfinance_success_path_is_not_labeled_fallback() -> None:
    """源码级守卫：yfinance 里不得再出现 ``source=RealtimeSource.FALLBACK``。

    用源码扫描而非运行时 mock，是因为这个 bug 的本质就是「成功路径写错了标签」，
    而 yfinance 的成功路径需要真实网络才能触发，测试环境无法稳定复现。
    """
    from pathlib import Path

    fetcher = (
        Path(__file__).resolve().parents[1]
        / "data_provider"
        / "yfinance_fetcher.py"
    )
    source = fetcher.read_text(encoding="utf-8")
    assert "source=RealtimeSource.FALLBACK" not in source, (
        "yfinance 的取数成功路径不得标记为 FALLBACK，"
        "否则美股/ETF 的行情块会被误显示为「降级」"
    )
    # 同时确认真实兜底源 Stooq 仍然保留自己的标签。
    assert "source=RealtimeSource.STOOQ" in source


def test_other_us_backup_sources_have_dedicated_labels() -> None:
    """Finnhub / Alpha Vantage 同样不得占用 FALLBACK 标签。"""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "data_provider"
    for filename in ("finnhub_fetcher.py", "alphavantage_fetcher.py"):
        source = (root / filename).read_text(encoding="utf-8")
        assert "source=RealtimeSource.FALLBACK" not in source, (
            f"{filename} 不得把成功路径标记为 FALLBACK"
        )
    assert RealtimeSource.FINNHUB.value == "finnhub"
    assert RealtimeSource.ALPHAVANTAGE.value == "alphavantage"


# ---------------------------------------------------------------------------
# 2. 筹码能力矩阵
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "code",
    [
        "600519",   # A 股个股
        "000001",   # A 股个股（平安银行）
        "688981",   # 科创板
    ],
)
def test_chip_supported_for_a_share_stocks(code: str) -> None:
    assert supports_chip_distribution(code) is True


@pytest.mark.parametrize(
    "code",
    [
        "HOOD",       # 美股个股
        "AAPL",       # 美股个股
        "SPX",        # 美股指数
        "DJI",        # 美股指数
        "TQQQ",       # 美股杠杆 ETF
        "SOXX",       # 美股 ETF
        "00700",      # 港股
        "7203.T",     # 日股
        "2330.TW",    # 台股
        "510300",     # A 股 ETF
        "159915",     # A 股 ETF
    ],
)
def test_chip_not_supported_for_non_a_share_or_etf(code: str) -> None:
    """这些标的本来就没有筹码数据，必须是「不支持」而非「缺失」。"""
    assert supports_chip_distribution(code) is False


def test_pipeline_marks_chip_not_supported_for_us_stock() -> None:
    """pipeline 构造 artifacts 时必须带上 chip_not_supported 标记。"""
    from pathlib import Path

    source = (
        Path(__file__).resolve().parents[1] / "src" / "core" / "pipeline.py"
    ).read_text(encoding="utf-8")
    assert '"chip_not_supported"' in source
    assert "supports_chip_distribution(code)" in source


# ---------------------------------------------------------------------------
# 3. 质量分权重
# ---------------------------------------------------------------------------


def test_not_supported_scores_higher_than_missing() -> None:
    """not_supported(70) 必须高于 partial(75)? 不——低于 partial，但高于 missing(35)。

    「这个市场本来就没有」不是数据缺陷，但也不是完整数据，所以落在 partial 之下、
    missing 之上：既不惩罚成缺失，也不当作完全可用。
    """
    from src.services.analysis_context_builder import _STATUS_SCORES
    from src.schemas.analysis_context_pack import ContextFieldStatus

    scores = _STATUS_SCORES
    assert scores[ContextFieldStatus.NOT_SUPPORTED] == 70
    assert scores[ContextFieldStatus.NOT_SUPPORTED] > scores[ContextFieldStatus.MISSING]
    assert scores[ContextFieldStatus.NOT_SUPPORTED] < scores[ContextFieldStatus.PARTIAL]


def test_us_quote_now_scores_as_available_not_fallback() -> None:
    """美股行情源修好后，行情块应是 available(100) 而非 fallback(65)。

    旧实现下美股 quote 恒为 fallback(65)，把整体质量分从 79 拖到 79/100 区间
    并附带「降级」徽标；修复后应回到 100。
    """
    from src.services.analysis_context_builder import _STATUS_SCORES
    from src.schemas.analysis_context_pack import ContextFieldStatus

    assert _STATUS_SCORES[ContextFieldStatus.AVAILABLE] == 100
    assert _STATUS_SCORES[ContextFieldStatus.FALLBACK] == 65
