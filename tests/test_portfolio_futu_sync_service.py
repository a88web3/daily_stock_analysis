# -*- coding: utf-8 -*-
"""Unit tests for the Futu -> portfolio mirror sync service (fake SDK)."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd

from src.config import Config
from src.storage import DatabaseManager
from src.services.portfolio_service import PortfolioService
from src.services import portfolio_futu_sync_service as sync_module
from src.services.portfolio_futu_sync_service import (
    FutuSyncError,
    PortfolioFutuSyncService,
)

POSITIONS = [
    {"code": "US.TQQQ", "stock_name": "UltraPro QQQ", "qty": 30.0, "position_side": "LONG",
     "cost_price": 58.948, "market_val": 1470.0, "currency": "USD"},
    {"code": "US.SOXL", "stock_name": "Direxion 3x Semi", "qty": 45.0, "position_side": "LONG",
     "cost_price": 56.926, "market_val": 1671.78, "currency": "USD"},
    # option code: must be skipped (18 chars > String(16), unsupported type)
    {"code": "US.TQQQ270115P60000", "stock_name": "TQQQ 270115 60P", "qty": -2.0, "position_side": "SHORT",
     "cost_price": 13.52, "market_val": -3232.1, "currency": "USD"},
    {"code": "US.TQQQ270115P50000", "stock_name": "TQQQ 270115 50P", "qty": 2.0, "position_side": "LONG",
     "cost_price": 5.005, "market_val": 1781.32, "currency": "USD"},
    # zero qty row ignored
    {"code": "US.ZZZZ", "stock_name": "Flat", "qty": 0.0, "position_side": "LONG",
     "cost_price": 1.0, "market_val": 0.0, "currency": "USD"},
]

FUNDS = {
    "currency": "HKD",
    "total_assets": 25947.53,
    "cash": 2220.76,
    "market_val": 23789.62,
    "power": 641.05,
    "maintenance_margin": 33377.67,
    "risk_level": "N/A",
    "hk_cash": 2838.76,
    "us_cash": -78.94,
    "cn_cash": 0.0,
    "jp_cash": 0.0,
    "sg_cash": 0.0,
}


class _FakeTradeContext:
    def __init__(self, positions=None, funds=None, fail_positions=False):
        self.positions = POSITIONS if positions is None else positions
        self.funds = FUNDS if funds is None else funds
        self.fail_positions = fail_positions
        self.closed = False

    def position_list_query(self, **kwargs):
        if self.fail_positions:
            return 1, "NN_ProtoRet_SvrReply"
        return 0, pd.DataFrame(self.positions)

    def accinfo_query(self, **kwargs):
        return 0, pd.DataFrame([self.funds])

    def close(self):
        self.closed = True


def _fake_api(context):
    return SimpleNamespace(
        OpenSecTradeContext=lambda **kw: context,
        TrdMarket=SimpleNamespace(NONE="NONE"),
        TrdEnv=SimpleNamespace(REAL="REAL"),
        RET_OK=0,
    )


class PortfolioFutuSyncServiceTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.env_path = Path(self.temp_dir.name) / ".env"
        self.db_path = Path(self.temp_dir.name) / "futu_sync_test.db"
        self.env_path.write_text(
            "\n".join(
                [
                    "STOCK_LIST=600519",
                    "GEMINI_API_KEY=test",
                    "ADMIN_AUTH_ENABLED=false",
                    f"DATABASE_PATH={self.db_path}",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        os.environ["ENV_FILE"] = str(self.env_path)
        os.environ["DATABASE_PATH"] = str(self.db_path)
        Config.reset_instance()
        DatabaseManager.reset_instance()
        self.service = PortfolioService()
        self.account = self.service.create_account(
            name="futu", broker="Futu", market="us", base_currency="CNY"
        )

    def tearDown(self) -> None:
        Config.reset_instance()
        DatabaseManager.reset_instance()
        os.environ.pop("ENV_FILE", None)
        os.environ.pop("DATABASE_PATH", None)
        self.temp_dir.cleanup()

    def _sync(self, context, futu_acc_id=None):
        api = _fake_api(context)
        accounts = [SimpleNamespace(acc_id=9001, security_firm="FUTUSECURITIES")]
        with patch(
            "src.brokers.futu.portfolio._load_futu_api", return_value=api
        ), patch(
            "src.brokers.futu.portfolio._connection_settings",
            return_value=("127.0.0.1", 11111),
        ), patch(
            "src.brokers.futu.portfolio._discover_real_accounts",
            return_value=accounts,
        ), patch(
            "src.brokers.futu.portfolio._safe_close", lambda ctx: None
        ), patch(
            "src.services.portfolio_service.PortfolioService.refresh_fx_rates",
            return_value={"updated_count": 0, "error_count": 0},
        ):
            svc = PortfolioFutuSyncService(portfolio_service=self.service)
            return svc.sync_account(
                portfolio_account_id=self.account["id"], futu_acc_id=futu_acc_id
            )

    def test_mirrors_long_stock_positions_with_analysis_symbols(self) -> None:
        result = self._sync(_FakeTradeContext())

        self.assertEqual(result["trades_created"], 2)
        self.assertEqual(
            [p["code"] for p in result["mirrored_positions"]], ["US.TQQQ", "US.SOXL"]
        )
        skipped_codes = {s["code"] for s in result["skipped"]}
        self.assertEqual(
            skipped_codes,
            {"US.TQQQ270115P60000", "US.TQQQ270115P50000"},
        )

        # ledger rows must carry the analysis symbol form for price lookup
        from src.repositories.portfolio_repo import PortfolioRepository
        from src.storage import PortfolioTrade

        repo = PortfolioRepository()
        with repo.db.get_session() as session:
            rows = (
                session.query(PortfolioTrade)
                .filter_by(account_id=self.account["id"], note=sync_module.TRADE_NOTE)
                .all()
            )
        symbols = sorted(row.symbol for row in rows)
        self.assertEqual(symbols, ["SOXL", "TQQQ"])

    def test_last_sync_at_reflects_mirrored_ledger_rows(self) -> None:
        """last_sync_at reads the ledger (pure DB), so it survives restart and
        shows even when OpenD is offline."""
        svc = PortfolioFutuSyncService(portfolio_service=self.service)

        # No sync yet -> None.
        self.assertIsNone(svc.last_sync_at())

        self._sync(_FakeTradeContext())

        stamp = svc.last_sync_at()
        self.assertIsNotNone(stamp)
        # ISO-8601 parseable
        datetime.fromisoformat(stamp)

    def test_list_status_includes_last_sync_at(self) -> None:
        """list_status must expose last_sync_at without needing OpenD to have run."""
        svc = PortfolioFutuSyncService(portfolio_service=self.service)
        accounts = [SimpleNamespace(acc_id=9001, security_firm="FUTUSECURITIES")]
        with patch(
            "src.brokers.futu.portfolio._load_futu_api", return_value=_fake_api(_FakeTradeContext())
        ), patch(
            "src.brokers.futu.portfolio._connection_settings",
            return_value=("127.0.0.1", 11111),
        ), patch(
            "src.brokers.futu.portfolio._discover_real_accounts", return_value=accounts
        ), patch(
            "src.brokers.futu.portfolio._safe_close", lambda ctx: None
        ):
            status = svc.list_status()

        self.assertIn("last_sync_at", status)
        self.assertIn("accounts", status)

    def test_snapshot_derives_positions_after_sync(self) -> None:
        self._sync(_FakeTradeContext())
        snapshot = self.service.get_portfolio_snapshot(
            account_id=self.account["id"], as_of=date.today()
        )
        account_payload = snapshot["accounts"][0]
        positions = {p["symbol"]: p for p in account_payload["positions"]}
        self.assertIn("TQQQ", positions)
        self.assertIn("SOXL", positions)
        self.assertEqual(positions["TQQQ"]["quantity"], 30.0)

    def test_resync_replaces_previous_mirror_rows(self) -> None:
        first = self._sync(_FakeTradeContext())
        second = self._sync(_FakeTradeContext())

        self.assertEqual(first["rows_replaced"], 0)
        # second run deletes the 2 trades + 2 cash rows written by the first
        self.assertEqual(second["rows_replaced"], 4)

        from src.repositories.portfolio_repo import PortfolioRepository
        from src.storage import PortfolioTrade

        repo = PortfolioRepository()
        with repo.db.get_session() as session:
            count = (
                session.query(PortfolioTrade)
                .filter_by(account_id=self.account["id"], note=sync_module.TRADE_NOTE)
                .count()
            )
        self.assertEqual(count, 2)

    def test_opening_cash_injection_preserves_per_currency_balance(self) -> None:
        result = self._sync(_FakeTradeContext())
        events = {e["currency"]: e["amount"] for e in result["cash_events"]}
        # opening = live cash + mirrored cost: USD -78.94 + (30*58.948+45*56.926)
        usd_cost = 30 * 58.948 + 45 * 56.926
        self.assertAlmostEqual(events["USD"], -78.94 + usd_cost, places=4)
        self.assertAlmostEqual(events["HKD"], 2838.76, places=4)

    def test_negative_opening_cash_is_skipped(self) -> None:
        funds = dict(FUNDS, hk_cash=-10.0, us_cash=-999999.0)
        result = self._sync(_FakeTradeContext(funds=funds))
        currencies = [e["currency"] for e in result["cash_events"]]
        self.assertNotIn("USD", currencies)  # -999999 + cost still negative

    def test_position_query_failure_raises_sync_error(self) -> None:
        with self.assertRaises(FutuSyncError):
            self._sync(_FakeTradeContext(fail_positions=True))

    def test_short_only_account_mirrors_nothing(self) -> None:
        short_only = [
            {"code": "US.AAPL", "stock_name": "Apple", "qty": -5.0, "position_side": "SHORT",
             "cost_price": 200.0, "market_val": -1000.0, "currency": "USD"},
        ]
        result = self._sync(_FakeTradeContext(positions=short_only))
        self.assertEqual(result["trades_created"], 0)
        self.assertEqual(len(result["skipped"]), 1)
        self.assertIn("空头", result["skipped"][0]["reason"])


if __name__ == "__main__":
    unittest.main()
