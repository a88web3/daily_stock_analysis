# -*- coding: utf-8 -*-
"""DSA-29 P1-1: report display fixes regression tests.

Two shipped-report defects:

1. ``量比 None (缩量) | 换手率 None%`` — the LLM returns an explicit JSON
   ``null`` for unavailable fields; renderers used ``d.get(key, 'N/A')``
   which only fires on a *missing* key, so the literal string "None" leaked
   into Telegram/reports. Fix: dashboard None leaves are normalized to 'N/A'
   at the parse boundary (``_replace_none_leaves``), while container-typed
   keys and chip reason keys keep ``None`` so downstream guards
   (``or {}`` / ``is_chip_structure_unavailable``) are unchanged.

2. ``73.83 元`` for US stocks — price units were hardcoded to the A-share
   currency. Fix: ``get_price_unit``/``get_currency_iso`` market mapping;
   zh prompt templates (system ``XX元`` examples, user tables,
   ``_format_amount``) now follow the instrument's actual currency while
   A-share output stays byte-identical.
"""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

try:
    import litellm  # noqa: F401
except ModuleNotFoundError:
    from tests.litellm_stub import ensure_litellm_stub

    ensure_litellm_stub()

from src.analyzer import GeminiAnalyzer, _replace_none_leaves
from src.market_context import get_currency_iso, get_price_unit


def _make_analyzer():
    with patch.object(GeminiAnalyzer, "_init_litellm", return_value=None):
        return GeminiAnalyzer(use_legacy_default_prompt=True)


class PriceUnitMappingTestCase(unittest.TestCase):
    def test_market_currency_mapping(self) -> None:
        cases = {
            "600519": ("元", "CNY"),
            "AAPL": ("美元", "USD"),
            "TQQQ": ("美元", "USD"),
            "BRK.B": ("美元", "USD"),
            "00700": ("港元", "HKD"),
            "HK00700": ("港元", "HKD"),
            "7203.T": ("日元", "JPY"),
            "005930.KS": ("韩元", "KRW"),
            "2330.TW": ("新台币", "TWD"),
        }
        for code, (unit, iso) in cases.items():
            with self.subTest(code=code):
                self.assertEqual(get_price_unit(code, "zh"), unit)
                self.assertEqual(get_currency_iso(code), iso)

    def test_english_templates_keep_no_unit_suffix(self) -> None:
        # en/ko 模板历来不带单位后缀；工具层必须继续返回空串。
        self.assertEqual(get_price_unit("AAPL", "en"), "")
        self.assertEqual(get_price_unit("600519", "ko"), "")

    def test_unknown_code_falls_back_to_cny_semantics(self) -> None:
        self.assertEqual(get_price_unit("", "zh"), "元")
        self.assertEqual(get_price_unit("XXXXXXX", "zh"), "元")


class SystemPromptCurrencyTestCase(unittest.TestCase):
    def test_us_stock_system_prompt_uses_usd_example_unit(self) -> None:
        analyzer = _make_analyzer()
        prompt = analyzer._get_analysis_system_prompt("zh", stock_code="TQQQ")
        self.assertIn("XX美元", prompt)
        self.assertNotIn("XX元", prompt)

    def test_a_share_system_prompt_is_byte_identical(self) -> None:
        analyzer = _make_analyzer()
        prompt = analyzer._get_analysis_system_prompt("zh", stock_code="600519")
        self.assertIn("XX元", prompt)
        self.assertNotIn("XX美元", prompt)
        # 「理想买入点：XX元」示例必须原样保留（A 股零行为变化）
        self.assertIn("理想买入点：XX元（在MA5附近）", prompt)

    def test_hk_stock_system_prompt_uses_hkd(self) -> None:
        analyzer = _make_analyzer()
        prompt = analyzer._get_analysis_system_prompt("zh", stock_code="00700")
        self.assertIn("XX港元", prompt)
        self.assertNotIn("XX元（", prompt)


class UserPromptCurrencyTestCase(unittest.TestCase):
    def _format(self, code):
        analyzer = _make_analyzer()
        fake_cfg = SimpleNamespace(news_max_age_days=3, news_strategy_profile="short")
        context = {
            "code": code,
            "date": "2026-12-03",
            "today": {"close": 52.27, "open": 51.0, "high": 53.0, "low": 51.0,
                      "pct_chg": -0.78, "volume": 12345678, "amount": 234567890.0,
                      "ma5": 49.98, "ma10": 48.78, "ma20": 52.49},
            "yesterday": {"close": 50.37},
            "realtime": {"price": 52.27, "total_mv": 987654321.0, "circ_mv": 123456.0},
        }
        with patch("src.analyzer.get_config", return_value=fake_cfg):
            return analyzer._format_prompt(context, "TestCo", news_context=None, report_language="zh")

    def test_us_prompt_tables_use_usd_not_yuan(self) -> None:
        prompt = self._format("TQQQ")
        self.assertIn("52.27 美元", prompt)
        self.assertIn("2.35 亿美元", prompt)
        self.assertNotIn("52.27 元", prompt)
        self.assertNotIn("亿 元", prompt)
        self.assertNotIn("2.35 亿元", prompt)

    def test_a_share_prompt_keeps_yuan(self) -> None:
        prompt = self._format("600519")
        self.assertIn("52.27 元", prompt)
        self.assertIn("2.35 亿元", prompt)

    def test_english_prompt_has_no_currency_word(self) -> None:
        analyzer = _make_analyzer()
        fake_cfg = SimpleNamespace(news_max_age_days=3, news_strategy_profile="short")
        context = {
            "code": "AAPL",
            "date": "2026-12-03",
            "today": {"close": 250.0, "volume": 12345678},
            "yesterday": {"close": 245.0},
        }
        with patch("src.analyzer.get_config", return_value=fake_cfg):
            prompt = analyzer._format_prompt(context, "Apple", news_context=None, report_language="en")
        self.assertNotIn("美元", prompt)
        self.assertNotIn(" 元", prompt)


class NoneLeafNormalizationTestCase(unittest.TestCase):
    def test_scalar_none_becomes_na(self) -> None:
        dashboard = {
            "data_perspective": {
                "volume_analysis": {"volume_ratio": None, "turnover_rate": None, "volume_status": "缩量"},
                "price_position": {"ma5": 49.98, "support_level": None},
            },
            "battle_plan": {"sniper_points": {"ideal_buy": None, "stop_loss": 48.0}},
        }
        _replace_none_leaves(dashboard)
        va = dashboard["data_perspective"]["volume_analysis"]
        self.assertEqual(va["volume_ratio"], "N/A")
        self.assertEqual(va["turnover_rate"], "N/A")
        self.assertEqual(va["volume_status"], "缩量")
        self.assertEqual(dashboard["data_perspective"]["price_position"]["support_level"], "N/A")
        self.assertEqual(dashboard["battle_plan"]["sniper_points"]["ideal_buy"], "N/A")
        self.assertEqual(dashboard["battle_plan"]["sniper_points"]["stop_loss"], 48.0)

    def test_container_and_reason_keys_keep_none(self) -> None:
        dashboard = {
            "data_perspective": None,
            "chip_structure": {"chip_unavailable_reason": None, "avg_cost": None},
            "action_checklist": None,
        }
        _replace_none_leaves(dashboard)
        self.assertIsNone(dashboard["data_perspective"])
        self.assertIsNone(dashboard["action_checklist"])
        self.assertIsNone(dashboard["chip_structure"]["chip_unavailable_reason"])
        self.assertEqual(dashboard["chip_structure"]["avg_cost"], "N/A")

    def test_depth_cap_prevents_runaway_recursion(self) -> None:
        node = {}
        root = node
        for _ in range(10):
            node["child"] = {}
            node = node["child"]
        node["deep_none"] = None
        _replace_none_leaves(root)
        # 超出 _NONE_LEAF_SCAN_MAX_DEPTH 的层不动，函数不抛异常即达标。
        self.assertIn("deep_none", node)

    def test_notification_render_no_longer_prints_none(self) -> None:
        # 渲染端形态回归：归一化后的 dashboard 走 .get(key,'N/A') 不再产出 "None"。
        vol_data = {"volume_ratio": None, "turnover_rate": None, "volume_status": "缩量"}
        _replace_none_leaves(vol_data)
        line = (
            f"量比 {vol_data.get('volume_ratio', 'N/A')} ({vol_data.get('volume_status', '')}) | "
            f"换手率 {vol_data.get('turnover_rate', 'N/A')}%"
        )
        self.assertNotIn("None", line)
        self.assertEqual(line, "量比 N/A (缩量) | 换手率 N/A%")

    def test_parse_response_boundary_normalizes_dashboard(self) -> None:
        analyzer = _make_analyzer()
        raw = (
            '{"code":"TQQQ","decision_type":"hold","sentiment_score":50,'
            '"dashboard":{"data_perspective":{"volume_analysis":'
            '{"volume_ratio":null,"turnover_rate":null,"volume_status":"缩量"}}},'
            '"trend_prediction":"震荡","operation_advice":"持有"}'
        )
        result = analyzer._parse_response(raw, "TQQQ", "TestCo")
        va = result.dashboard["data_perspective"]["volume_analysis"]
        self.assertEqual(va["volume_ratio"], "N/A")
        self.assertEqual(va["turnover_rate"], "N/A")


if __name__ == "__main__":
    unittest.main()
