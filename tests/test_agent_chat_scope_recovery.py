# -*- coding: utf-8 -*-
"""DSA-24: 美股问股 stock_scope_violation 误报修复。

现场证据（2026-11-28 10:5x，/api/v1/agent/chat 会话 dsa24-repro-003）：
"SOXL 走势如何，现在适合买入吗" 被判为 maintain（无目标）→ strict scope 为空
→ 行情/K线/技术工具全部返回 stock_scope_violation。

根因链：
1. ``_OBJECT_QUESTION`` 谓词表缺少 ``走势如何 / 行情怎么样 / 技术面如何`` 等
   常见 "主语 + 谓语" 绑定形式（只认 ``怎么样/如何`` 紧贴或 "能买吗" 类）；
2. LLM 有时以 Yahoo 风格 ``TQQQ.US`` 复述代码，parser 的 canonical 是
   ``TQQQ.US``，与 scope 内 ``TQQQ`` 不相等，strict 校验 LookupError。

修复必须同时保留原保护：无关股票仍被拦截。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.agent.chat_object_decision import decide_chat_object
from src.agent.stock_scope import StockIdentity, StockScope
from src.agent.tools.execution import (
    _guard_tool_stock_scope,
    _validated_chat_tool_target,
    _strip_us_suffix_variant,
)
from src.services.agent_chat_session_service import _stock_lookup


REGISTRY, LOOKUP = _stock_lookup()


def _scope_for(*codes: str) -> StockScope:
    identities = tuple(
        StockIdentity(code, code, "stock", None) for code in codes
    )
    return StockScope(
        expected_stock_code=codes[0] if codes else "",
        allowed_stock_codes={i.stock_code for i in identities},
        mode="switch",
        strict=True,
        identities=identities,
    )


# ---------------------------------------------------------------------------
# 1. 目标判定：明确带代码的中文问句必须绑定目标（DSA-24 根因 1）
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "message,expected",
    [
        ("SOXL 走势如何，现在适合买入吗", "SOXL"),
        ("TQQQ 现在还能买吗", "TQQQ"),
        ("AAPL 最近怎么样", "AAPL"),
        ("SOXX 技术面如何", "SOXX"),
        ("600519 行情怎么样", "600519"),
        ("TSLA 基本面如何", "TSLA"),
    ],
)
def test_explicit_code_question_confirms_target(message, expected):
    decision = decide_chat_object(message, None, REGISTRY, LOOKUP)
    assert decision.kind == "confirm", decision
    assert decision.target.identity.stock_code == expected


def test_generic_question_without_code_does_not_bind():
    """保护机制不变：泛问题（无代码）仍不猜测标的。"""
    for message in ("今天大盘如何", "最近有什么机会", "它怎么样"):
        decision = decide_chat_object(message, None, REGISTRY, LOOKUP)
        assert decision.kind != "confirm", message


def test_comparison_still_returns_participants():
    decision = decide_chat_object("TQQQ 和 SOXL 哪个好", None, REGISTRY, LOOKUP)
    assert decision.kind == "compare"
    assert {p.stock_code for p in decision.participants} == {"TQQQ", "SOXL"}


# ---------------------------------------------------------------------------
# 2. 工具 scope 校验：Yahoo 风格后缀不再误拦（根因 2）
# ---------------------------------------------------------------------------

def test_strip_us_suffix_variant():
    assert _strip_us_suffix_variant("TQQQ.US") == "TQQQ"
    assert _strip_us_suffix_variant("soxl.us") == "soxl"
    assert _strip_us_suffix_variant("US.TQQQ") is None
    assert _strip_us_suffix_variant("600519.SH") is None
    assert _strip_us_suffix_variant("A.B.C") is None


def test_yahoo_suffix_target_passes_strict_scope():
    scope = _scope_for("TQQQ")
    access = _validated_chat_tool_target(scope, "TQQQ.US", REGISTRY)
    assert access.identity.stock_code == "TQQQ"


def test_out_of_scope_stock_is_still_blocked():
    """核心保护：不在 scope 的美股必须继续被拦截，不能因修复放行任意标的。"""
    scope = _scope_for("SOXL")
    with pytest.raises(LookupError):
        _validated_chat_tool_target(scope, "NVDA", REGISTRY)
    with pytest.raises(LookupError):
        _validated_chat_tool_target(scope, "600519", REGISTRY)


def _production_registry():
    """Use the real tool definitions the chat agent executes against."""
    from src.agent.tools.registry import ToolRegistry
    from src.agent.tools.data_tools import get_realtime_quote_tool, get_daily_history_tool

    registry = ToolRegistry()
    registry.register(get_realtime_quote_tool)
    registry.register(get_daily_history_tool)
    return registry


def test_guard_blocks_unlisted_us_code_end_to_end():
    registry = _production_registry()
    scope = _scope_for("TQQQ")

    blocked = _guard_tool_stock_scope(
        registry,
        "get_realtime_quote",
        {"stock_code": "NVDA"},
        scope,
        index_registry=REGISTRY,
    )
    assert blocked is not None and blocked["error"] == "stock_scope_violation"

    allowed_bare = _guard_tool_stock_scope(
        registry,
        "get_realtime_quote",
        {"stock_code": "TQQQ"},
        scope,
        index_registry=REGISTRY,
    )
    assert allowed_bare is None

    allowed_suffix = _guard_tool_stock_scope(
        registry,
        "get_realtime_quote",
        {"stock_code": "TQQQ.US"},
        scope,
        index_registry=REGISTRY,
    )
    assert allowed_suffix is None


def test_empty_strict_scope_still_blocks_everything():
    """无目标会话不得获得任何股票工具权限（原保护语义）。"""
    registry = _production_registry()
    empty = StockScope(
        expected_stock_code="",
        allowed_stock_codes=set(),
        mode="maintain",
        strict=True,
        identities=(),
    )
    blocked = _guard_tool_stock_scope(
        registry,
        "get_realtime_quote",
        {"stock_code": "TQQQ"},
        empty,
        index_registry=REGISTRY,
    )
    assert blocked is not None and blocked["error"] == "stock_scope_violation"
