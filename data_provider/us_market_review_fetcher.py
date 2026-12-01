# -*- coding: utf-8 -*-
"""DSA-26: 美股大盘复盘数据采集器（复用既有 yfinance 序列原语，不重建分析系统）。

设计约束（来自 doc/todo.md DSA-26）：
- 优先复用 Yfinance：一次 ``yf.download`` 批量取回全部符号，避免 N 次串行请求
  导致的超时叠加（实测 ~20 符号批量 0.4–0.5s，逐个 Ticker 约 15s+）。
- 缺失数据明确标注（status=not_supported/error + error 文本），绝不编造。
- 全部抓取受单一墙钟预算约束，预算耗尽时剩余符号标记 timeout，不卡死复盘。
- 只做「取数 + 归一」，不在此处下结论；AI 综合分析仍由 MarketAnalyzer 承担。

覆盖用户要求的分组：
1 主指数 SPX/IXIC/NDX/DJI/VIX；2 科技半导体 QQQ/SOXX/SMH；3 杠杆 TQQQ/SQQQ/SOXL/SOXS；
4 宏观 美元指数/美债/黄金/原油；6 行业轮动 ETF；7 情绪（广度代理 + 波动率）。
5 美联储/CPI/PCE/就业属事件类，无免费行情源 → 交由 news/intelligence，缺失标注。
"""

from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Dict, List, Optional, Sequence, Tuple

from data_provider.cross_asset_fetcher import (
    _change_pct,
    _coerce_date_value,
    _filter_close_to_target,
    _index_label_date,
)

logger = logging.getLogger(__name__)

# M-2: single source of truth for the batch-download wall-clock budget.
# The fetcher and MarketAnalyzer both use this; it is deliberately an internal
# constant (not a Config/env knob) until there is a real need to tune it.
US_REVIEW_FETCH_TIMEOUT_SECONDS = 15.0

# 分组定义：key -> (yfinance 符号, 中文展示名)。符号均已实测可取（2026-11-30）。
US_INDEX_SYMBOLS: Dict[str, Tuple[str, str]] = {
    "SPX": ("^GSPC", "标普500"),
    "IXIC": ("^IXIC", "纳斯达克综合"),
    "NDX": ("^NDX", "纳斯达克100"),
    "DJI": ("^DJI", "道琼斯工业"),
    "VIX": ("^VIX", "VIX恐慌指数"),
}
US_TECH_SEMI_SYMBOLS: Dict[str, Tuple[str, str]] = {
    "QQQ": ("QQQ", "纳指100ETF"),
    "SOXX": ("SOXX", "半导体ETF-iShares"),
    "SMH": ("SMH", "半导体ETF-VanEck"),
}
US_LEVERAGED_SYMBOLS: Dict[str, Tuple[str, str]] = {
    "TQQQ": ("TQQQ", "三倍做多纳指"),
    "SQQQ": ("SQQQ", "三倍做空纳指"),
    "SOXL": ("SOXL", "三倍做多半导体"),
    "SOXS": ("SOXS", "三倍做空半导体"),
}
US_MACRO_SYMBOLS: Dict[str, Tuple[str, str]] = {
    "DXY": ("DX-Y.NYB", "美元指数"),
    "US10Y": ("^TNX", "美债10年收益率"),
    "US2Y": ("^IRX", "美债13周收益率"),
    "GOLD": ("GC=F", "黄金期货"),
    "WTI": ("CL=F", "WTI原油期货"),
}
US_SECTOR_SYMBOLS: Dict[str, Tuple[str, str]] = {
    "XLK": ("XLK", "科技"),
    "XLF": ("XLF", "金融"),
    "XLE": ("XLE", "能源"),
    "XLV": ("XLV", "医疗保健"),
    "XLI": ("XLI", "工业"),
    "XLY": ("XLY", "非必需消费"),
    "XLP": ("XLP", "必需消费"),
    "XLU": ("XLU", "公用事业"),
}

# 分组 -> 符号表（顺序即抓取/展示顺序）
US_REVIEW_GROUPS: Dict[str, Dict[str, Tuple[str, str]]] = {
    "indices": US_INDEX_SYMBOLS,
    "tech_semi": US_TECH_SEMI_SYMBOLS,
    "leveraged": US_LEVERAGED_SYMBOLS,
    "macro": US_MACRO_SYMBOLS,
    "sector": US_SECTOR_SYMBOLS,
}


@dataclass
class UsReviewItem:
    """单标的行情，带质量四元组（status/source/as_of/stale/error），缺失明确标注。"""

    key: str
    symbol: str
    name: str
    group: str
    status: str = "not_supported"  # ok / not_supported / error / timeout
    value: Optional[float] = None
    prev_close: Optional[float] = None
    change_pct: Optional[float] = None
    as_of: Optional[str] = None
    stale: bool = False
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "key": self.key,
            "symbol": self.symbol,
            "name": self.name,
            "group": self.group,
            "status": self.status,
            "value": self.value,
            "prev_close": self.prev_close,
            "change_pct": self.change_pct,
            "as_of": self.as_of,
            "stale": self.stale,
            "error": self.error,
        }


@dataclass
class UsMarketReviewData:
    """美股大盘复盘数据包。"""

    trade_date: str
    items: Dict[str, UsReviewItem] = field(default_factory=dict)
    group_order: List[str] = field(default_factory=lambda: list(US_REVIEW_GROUPS))
    ok_count: int = 0
    missing_count: int = 0
    # M-1: ok items whose bar is an earlier session than the target date.
    stale_count: int = 0
    limitations: List[str] = field(default_factory=list)
    source_errors: List[str] = field(default_factory=list)

    def items_of(self, group: str) -> List[UsReviewItem]:
        return [it for it in self.items.values() if it.group == group]

    def to_safe_dict(self) -> Dict[str, Any]:
        """低敏视图：只暴露复盘需要的字段，按分组组织。"""
        return {
            "trade_date": self.trade_date,
            "ok_count": self.ok_count,
            "missing_count": self.missing_count,
            "stale_count": self.stale_count,
            "limitations": list(self.limitations),
            "groups": {
                group: [it.to_dict() for it in self.items_of(group)]
                for group in self.group_order
            },
        }


def _all_symbols() -> Dict[str, Tuple[str, Tuple[str, str]]]:
    """key -> (group, (symbol, name))，去重（同符号只下一次）。"""
    flat: Dict[str, Tuple[str, Tuple[str, str]]] = {}
    for group, table in US_REVIEW_GROUPS.items():
        for key, spec in table.items():
            if key in flat:
                continue
            flat[key] = (group, spec)
    return flat


def _batch_download(symbols: Sequence[str], *, deadline: float) -> Optional[Any]:
    """一次批量下载所有符号的近 10 日日线。

    H-2: ``deadline`` 必须真正约束网络 I/O，否则网络卡死/代理异常时主复盘会
    远超预算（fail-open 只能在请求返回之后才发生）。这里把剩余时间同时用于
    ``yfinance`` 的 ``timeout`` 与 ``requests`` 会话默认超时；超时抛
    :class:`DownloadBudgetExhausted` 由调用方归类为 ``timeout``。
    """
    if not symbols:
        return None
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise DownloadBudgetExhausted("no budget left before download")
    import yfinance as yf

    # period=10d 足够算出「目标日 vs 前一交易日」的涨跌；group_by 保持列可寻址。
    kwargs = {
        "period": "10d",
        "interval": "1d",
        "group_by": "column",
        "auto_adjust": False,
        "progress": False,
        "threads": True,
    }
    # yfinance 的 timeout= 在不支持的旧版本上会因未知关键字直接报错，
    # 因此做一次能力探测而不是假定。
    if _download_supports_timeout(yf):
        kwargs["timeout"] = max(0.5, remaining)

    session = _bounded_session(remaining)
    try:
        if session is not None:
            return yf.download(list(symbols), session=session, **kwargs)
        return yf.download(list(symbols), **kwargs)
    except Exception as exc:  # noqa: BLE001 - 交由调用方分类
        if _is_timeout_error(exc):
            raise DownloadBudgetExhausted(str(exc)) from exc
        raise
    finally:
        if session is not None:
            try:
                session.close()
            except Exception:  # noqa: BLE001 - 关闭失败不影响结果
                pass


def _download_supports_timeout(yf_module: Any) -> bool:
    try:
        import inspect

        return "timeout" in inspect.signature(yf_module.download).parameters
    except (TypeError, ValueError):  # pragma: no cover - 签名不可内省
        return False


def _bounded_session(remaining: float) -> Any:
    """构造带默认超时的 requests 会话，让底层 HTTP 也受预算约束。"""
    try:
        import requests
    except ImportError:  # pragma: no cover - requests 是 yfinance 的硬依赖
        return None

    session = requests.Session()

    def _apply_timeout(request: Any, **_kwargs: Any) -> Any:
        if request.timeout is None:
            request.timeout = max(0.5, remaining)
        return request

    session.hooks.setdefault("pre_request", []).append(_apply_timeout)
    return session


def _is_timeout_error(exc: BaseException) -> bool:
    if isinstance(exc, (TimeoutError,)):
        return True
    try:
        import requests
    except ImportError:  # pragma: no cover
        requests = None  # type: ignore[assignment]
    if requests is not None and isinstance(exc, requests.exceptions.Timeout):
        return True
    text = f"{type(exc).__name__}: {exc}".lower()
    return any(marker in text for marker in ("timeout", "timed out", "read timed out"))


class DownloadBudgetExhausted(Exception):
    """Raised when the yfinance batch download cannot finish within the budget."""


def _extract_series(
    data: Any, symbol: str, trade_date: date
) -> Optional[Tuple[date, float, float]]:
    """从批量结果里取出单符号的 (as_of, last_close, prev_close)。

    复用 ``_filter_close_to_target``：丢弃晚于目标交易日的 bar，避免把
    「今天」（如实时 VIX/期货）的数据当成目标复盘日的数据（对齐
    cross_asset_fetcher 的 OR-COR-d20b0d9f 语义，不编造目标日数值）。
    """
    if data is None:
        return None
    try:
        close = data["Close"] if "Close" in getattr(data, "columns", []) else None
        if close is None:
            return None
        series = close[symbol] if symbol in close.columns else None
        if series is None:
            return None
        series = series.dropna()
        if series.empty:
            return None
        filtered = _filter_close_to_target(series, trade_date)
        if filtered is None or filtered.empty:
            return None
        last = float(filtered.iloc[-1])
        prev = float(filtered.iloc[-2]) if len(filtered) > 1 else last
        if not math.isfinite(last) or not math.isfinite(prev) or last <= 0:
            return None
        as_of = _coerce_date_value(_index_label_date(filtered.index[-1]))
        return as_of, last, prev
    except Exception as exc:  # noqa: BLE001 - 单符号失败不影响其余
        logger.debug("[UsReviewData] extract %s failed: %s", symbol, exc)
        return None


class UsMarketReviewFetcher:
    """采集美股大盘复盘所需行情。fail-open：任何异常都降级为带标注的空数据包。"""

    def __init__(
        self,
        *,
        timeout_seconds: float = US_REVIEW_FETCH_TIMEOUT_SECONDS,
    ) -> None:
        self._timeout = float(timeout_seconds)

    def fetch(self, trade_date: Optional[date] = None) -> UsMarketReviewData:
        target = trade_date or date.today()
        flat = _all_symbols()
        unique_symbols = sorted({spec[0] for _, spec in flat.values()})
        deadline = time.monotonic() + self._timeout

        data = None
        timed_out = False
        try:
            data = _batch_download(unique_symbols, deadline=deadline)
        except DownloadBudgetExhausted as exc:
            timed_out = True
            logger.warning("[UsReviewData] batch download exceeded %.1fs budget: %s", self._timeout, exc)
        except Exception as exc:  # noqa: BLE001 - 批量下载失败整体降级
            logger.warning("[UsReviewData] batch download failed: %s", exc)

        result = UsMarketReviewData(trade_date=target.isoformat())
        if data is None and timed_out:
            result.limitations.append("us_batch_download_timeout")
            result.source_errors.append(
                f"yfinance batch download exceeded {self._timeout:.1f}s budget"
            )
        elif data is None:
            result.limitations.append("us_batch_download_failed")
            result.source_errors.append("yfinance batch download returned no data")

        for key, (group, (symbol, name)) in flat.items():
            item = UsReviewItem(key=key, symbol=symbol, name=name, group=group)
            if data is None:
                item.status = "error"
                item.error = "timeout" if timed_out else "no_data"
            else:
                series = _extract_series(data, symbol, target)
                if series is None:
                    item.status = "not_supported"
                    item.error = "no_data"
                else:
                    as_of, last, prev = series
                    if as_of is None:
                        # M-1: an undated bar cannot be proven to be (or to
                        # precede) the target session, so it must not enter the
                        # prompt as quantitative target-day data.
                        item.status = "not_supported"
                        item.error = "undated_bar"
                    else:
                        item.status = "ok"
                        item.value = round(last, 4)
                        item.prev_close = round(prev, 4)
                        item.change_pct = _change_pct(last, prev)
                        item.as_of = as_of.isoformat()
                        # M-1 option B: an earlier-session bar may be used as a
                        # fallback, but `stale` now means exactly "not the
                        # target date" — never a 4-day grace period that lets
                        # a 1-day-old bar masquerade as target-day data. The
                        # prompt layer must surface `as of <date>` whenever
                        # stale is true.
                        item.stale = as_of != target
            result.items[key] = item
            if item.status == "ok":
                result.ok_count += 1
                if item.stale:
                    result.stale_count += 1
            else:
                result.missing_count += 1

        # 宏观事件类（FOMC/CPI/PCE/就业）无免费行情源，明确标注缺口而非编造。
        result.limitations.append(
            "fed_policy/cpi/pce/employment 属事件类数据，无行情源覆盖；"
            "由 news/intelligence 补充，缺失时在报告中显式标注，不推断具体数值。"
        )
        # 市场广度无免费全市场家数接口：用指数/ETF 涨跌结构作代理，缺失标注。
        result.limitations.append(
            "市场广度（涨跌家数/新高新低）无免费全市场数据；"
            "以指数与行业 ETF 的涨跌结构作代理，报告中不得编造具体家数。"
        )
        return result
