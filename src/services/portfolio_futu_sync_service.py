# -*- coding: utf-8 -*-
"""Futu margin-account sync into the local portfolio module.

The portfolio module derives positions from recorded trades/cash events. This
service mirrors the live Futu REAL (margin) account state into that ledger using
a replace-in-batch strategy:

1. Delete previous mirror rows (tagged via ``note`` prefix ``futu:sync:``).
2. Insert one synthetic ``buy`` trade per open LONG stock/ETF position
   (quantity=current qty, price=current cost basis) and one cash event per
   non-zero currency cash balance.
3. SHORT legs and option symbols (Futu codes longer than the ``String(16)``
   storage columns) are reported as skipped limitations instead of corrupting
   the ledger.

The mirrored ledger feeds the existing snapshot / risk / analysis pipeline
unchanged. Margin health data (power, maintenance margin, per-currency cash
including negative = financing) is returned alongside for UI display; it is a
live read, never persisted, because the trade-derivation model cannot represent
borrowings faithfully.
"""

from __future__ import annotations

import logging
import math
from datetime import date
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

SYNC_NOTE_PREFIX = "futu:sync:"
TRADE_NOTE = "futu:sync:position"
CASH_NOTE_IN = "futu:sync:cash-in"
CASH_NOTE_OUT = "futu:sync:cash-liability"
MAX_SYMBOL_LEN = 16  # PortfolioTrade.symbol / PortfolioPosition column width

MARKET_BY_PREFIX = {"US": "us", "HK": "hk", "SH": "cn", "SZ": "cn", "BJ": "cn"}
# accinfo_query per-currency cash columns (verified live on FutuOpenD 10.8)
_CASH_COLUMNS = (
    ("HKD", "hk_cash"),
    ("USD", "us_cash"),
    ("CNH", "cn_cash"),
    ("JPY", "jp_cash"),
    ("SGD", "sg_cash"),
)


class FutuSyncError(RuntimeError):
    """User-facing sync failure with an actionable message."""


def _futu_market(code: str) -> Optional[str]:
    prefix = code.split(".", 1)[0].upper() if "." in code else ""
    return MARKET_BY_PREFIX.get(prefix)


def _is_option_code(code: str) -> bool:
    # US option symbology like US.TQQQ270115P60000: underlying + yymmdd + C/P + strike
    import re

    return bool(re.match(r"^[A-Z]+\.[A-Z]+\d{6}[CP]\d+$", code.upper()))


class PortfolioFutuSyncService:
    """Mirror live Futu positions into the portfolio ledger (read-only on Futu)."""

    def __init__(self, portfolio_service=None, portfolio_repo=None):
        if portfolio_service is None:
            from src.services.portfolio_service import PortfolioService

            portfolio_service = PortfolioService()
        self.service = portfolio_service
        self.repo = portfolio_repo or portfolio_service.repo

    # ------------------------------------------------------------------ public

    def sync_account(
        self,
        *,
        portfolio_account_id: int,
        futu_acc_id: Optional[int] = None,
        as_of: Optional[date] = None,
    ) -> Dict[str, Any]:
        """Replace the Futu mirror batch for one portfolio account.

        ``futu_acc_id`` selects a specific Futu account. When omitted and
        several REAL accounts exist, the single account holding open positions
        is auto-selected; ambiguity (0 or 2+ funded accounts) raises so the
        caller can pass ``futu_acc_id`` explicitly.
        """
        from src.brokers.futu.portfolio import (
            FutuPortfolioError,
            _connection_settings,
            _discover_real_accounts,
            _load_futu_api,
        )

        snapshot_date = as_of or date.today()
        account = self.service._require_active_account(portfolio_account_id)

        api = _load_futu_api()
        host, port = _connection_settings()
        try:
            futu_accounts = _discover_real_accounts(api, host, port)
        except FutuPortfolioError as exc:
            raise FutuSyncError(str(exc)) from exc

        if futu_acc_id is None and len(futu_accounts) > 1:
            funded = []
            for acc in futu_accounts:
                raw = self._fetch_positions_and_funds(
                    api, host, port, acc, funds_required=False
                )
                if any(p["qty"] != 0 for p in raw["positions"]):
                    funded.append(acc)
            if len(funded) == 1:
                futu_accounts = funded
        selected = self._select_futu_account(futu_accounts, futu_acc_id)

        raw = self._fetch_positions_and_funds(api, host, port, selected)

        positions = [p for p in raw["positions"] if p["qty"] != 0]
        included, skipped = [], []
        for pos in positions:
            reason, analysis_code = self._skip_reason(pos)
            if reason:
                skipped.append({"code": pos["code"], "name": pos["name"], "reason": reason,
                                "qty": pos["qty"], "side": pos["side"]})
                continue
            pos["analysis_code"] = analysis_code
            included.append(pos)

        written = self._write_mirror(
            account=account,
            snapshot_date=snapshot_date,
            positions=included,
            funds=raw["funds"],
        )

        fx_note = None
        try:
            fx_summary = self.service.refresh_fx_rates(account_id=account.id)
            fx_note = {
                "updated_count": fx_summary.get("updated_count"),
                "error_count": fx_summary.get("error_count"),
            }
        except Exception as exc:  # non-fatal: snapshot keeps 1:1 fallback + fx_stale
            logger.warning("Futu sync FX refresh failed: %s", exc)
            fx_note = {"error": str(exc)[:120]}

        logger.info(
            "Futu sync: portfolio_account=%s futu_acc=%s mirrored=%s skipped=%s",
            account.name,
            selected.acc_id,
            len(included),
            len(skipped),
        )
        return {
            "portfolio_account_id": account.id,
            "portfolio_account_name": account.name,
            "futu_acc_id": selected.acc_id,
            "as_of": snapshot_date.isoformat(),
            "mirrored_positions": [
                {"code": p["code"], "name": p["name"], "qty": p["qty"],
                 "cost_price": p["cost_price"], "market_value": p["market_value"]}
                for p in included
            ],
            "skipped": skipped,
            "cash_events": written["cash_events"],
            "trades_created": written["trades_created"],
            "rows_replaced": written["rows_replaced"],
            "margin": raw["funds"],
            "fx": fx_note,
        }

    def last_sync_at(self) -> Optional[str]:
        """DSA-05 follow-up: 最近一次富途镜像落库时间（纯 DB，OpenD 掉线也可用）。

        以 ``futu:sync:*`` 标记流水的最大 created_at 为准；从未同步过返回 None。
        """
        from sqlalchemy import func, select

        from src.repositories.portfolio_repo import PortfolioTrade

        try:
            with self.repo.db.get_session() as session:
                value = session.execute(
                    select(func.max(PortfolioTrade.created_at)).where(
                        PortfolioTrade.note.in_((TRADE_NOTE, CASH_NOTE_IN, CASH_NOTE_OUT))
                    )
                ).scalar()
            return value.isoformat() if value else None
        except Exception as exc:  # noqa: BLE001 - status must stay fail-open.
            logger.debug("Futu last-sync lookup failed (fail-open): %s", exc)
            return None

    def list_status(self) -> Dict[str, Any]:
        """Read-only view: Futu REAL accounts with open-position counts."""
        from src.brokers.futu.portfolio import (
            FutuPortfolioError,
            _connection_settings,
            _discover_real_accounts,
            _load_futu_api,
            _safe_close,
        )

        api = _load_futu_api()
        host, port = _connection_settings()
        try:
            futu_accounts = _discover_real_accounts(api, host, port)
        except FutuPortfolioError as exc:
            raise FutuSyncError(str(exc)) from exc

        items = []
        for acc in futu_accounts:
            raw = self._fetch_positions_and_funds(api, host, port, acc, funds_required=False)
            items.append({
                "acc_id": acc.acc_id,
                "account_role": getattr(acc, "account_role", None),
                "position_count": sum(1 for p in raw["positions"] if p["qty"] != 0),
                "included_count": sum(1 for p in raw["positions"] if p["qty"] != 0 and not self._skip_reason(p)[0]),
                "skipped_count": sum(1 for p in raw["positions"] if p["qty"] != 0 and self._skip_reason(p)[0]),
            })
        return {"accounts": items, "last_sync_at": self.last_sync_at()}

    # ----------------------------------------------------------------- helpers

    @staticmethod
    def _select_futu_account(accounts, futu_acc_id: Optional[int]):
        if futu_acc_id is not None:
            for acc in accounts:
                if int(acc.acc_id) == int(futu_acc_id):
                    return acc
            raise FutuSyncError(f"未找到 Futu 账户 {futu_acc_id}（需为已登录的 REAL 账户）")
        if len(accounts) == 1:
            return accounts[0]
        raise FutuSyncError(
            "检测到多个 Futu REAL 账户（" + ", ".join(str(a.acc_id) for a in accounts) +
            "），请通过 futu_acc_id 指定"
        )

    def _fetch_positions_and_funds(self, api, host, port, acc, *, funds_required: bool = True) -> Dict[str, Any]:
        from src.brokers.futu.portfolio import FutuPortfolioError, _iter_rows, _safe_close

        context = None
        try:
            context = api.OpenSecTradeContext(
                host=host,
                port=port,
                filter_trdmarket=api.TrdMarket.NONE,
                security_firm=acc.security_firm,
            )
            ret, data = context.position_list_query(
                trd_env=api.TrdEnv.REAL,
                acc_id=acc.acc_id,
                refresh_cache=True,
            )
            if ret != api.RET_OK:
                raise FutuSyncError(f"查询 Futu 持仓失败: {data}")
            positions = []
            for row in _iter_rows(data, "Futu 持仓查询"):
                qty = self._to_float(row.get("qty"))
                if qty is None:
                    continue
                positions.append({
                    "code": str(row.get("code") or "").strip().upper(),
                    "name": str(row.get("stock_name") or "").strip(),
                    "qty": qty,
                    "side": str(row.get("position_side") or "").strip().upper(),
                    "cost_price": self._to_float(row.get("cost_price")) or 0.0,
                    "market_value": self._to_float(row.get("market_val")) or 0.0,
                    "currency": str(row.get("currency") or "").strip().upper(),
                })
            funds: Dict[str, Any] = {}
            ret2, funds_df = context.accinfo_query(trd_env=api.TrdEnv.REAL, acc_id=acc.acc_id)
            if ret2 == api.RET_OK and len(funds_df):
                row = funds_df.iloc[0]
                funds = {
                    "currency": str(row.get("currency") or ""),
                    "total_assets": self._to_float(row.get("total_assets")),
                    "cash": self._to_float(row.get("cash")),
                    "market_val": self._to_float(row.get("market_val")),
                    "power": self._to_float(row.get("power")),
                    "maintenance_margin": self._to_float(row.get("maintenance_margin")),
                    "risk_level": str(row.get("risk_level") or ""),
                    "cash_by_currency": {
                        cur: amount
                        for cur, col in _CASH_COLUMNS
                        if (amount := self._to_float(row.get(col))) not in (None, 0.0)
                    },
                }
            elif funds_required:
                raise FutuSyncError(f"查询 Futu 账户资金失败: {funds_df}")
            return {"positions": positions, "funds": funds}
        except FutuSyncError:
            raise
        except Exception as exc:  # SDK/network translation
            from src.brokers.futu.portfolio import FutuPortfolioError as _FPE
            if isinstance(exc, _FPE):
                raise FutuSyncError(str(exc)) from exc
            raise FutuSyncError(f"查询 Futu 账户失败: {exc}") from exc
        finally:
            _safe_close(context)

    @staticmethod
    def _to_float(value) -> Optional[float]:
        try:
            out = float(value)
        except (TypeError, ValueError):
            return None
        return out if math.isfinite(out) else None

    @staticmethod
    def _skip_reason(pos: Dict[str, Any]) -> "tuple[Optional[str], Optional[str]]":
        """Return (skip_reason, analysis_code). reason=None means mirrorable.

        ``analysis_code`` is the pipeline format (``TQQQ`` / ``HK03690``) used as
        the ledger symbol, so snapshot price lookup hits StockDaily.code — the
        raw Futu form ``US.TQQQ`` never matches and yields market value 0.
        """
        from src.brokers.futu.portfolio import _to_analysis_code

        code = pos["code"]
        if not code or "." not in code:
            return "无法识别市场前缀（非 A/港/美标的）", None
        if _is_option_code(code):
            return "期权持仓暂不支持镜像（代码超出组合流水存储宽度）", None
        if pos["side"] == "SHORT":
            return "空头持仓（组合流水模型仅镜像多头，做空敞口请人工参考保证金报告）", None
        if pos["side"] != "LONG":
            return "无法确认多空方向", None
        if pos["cost_price"] <= 0:
            return "成本价缺失或非正", None
        analysis_code = _to_analysis_code(code)
        if not analysis_code:
            return "无法转换为分析代码（可能非股票/ETF类型）", None
        if len(analysis_code) > MAX_SYMBOL_LEN:
            return f"代码超过 {MAX_SYMBOL_LEN} 字符，无法入库", None
        return None, analysis_code

    def _write_mirror(self, *, account, snapshot_date: date, positions, funds) -> Dict[str, Any]:
        from src.repositories.portfolio_repo import PortfolioTrade, PortfolioCashLedger
        from sqlalchemy import delete, select

        rows_replaced = 0
        trades_created = 0
        cash_events = []

        with self.repo.portfolio_write_session() as session:
            for model, note_values in (
                (PortfolioTrade, (TRADE_NOTE,)),
                (PortfolioCashLedger, (CASH_NOTE_IN, CASH_NOTE_OUT)),
            ):
                stmt = delete(model).where(
                    model.account_id == account.id,
                    model.note.in_(note_values),
                )
                result = session.execute(stmt)
                rows_replaced += int(result.rowcount or 0)

            for pos in positions:
                market = _futu_market(pos["code"])
                session.add(
                    PortfolioTrade(
                        account_id=account.id,
                        trade_uid=None,
                        symbol=pos.get("analysis_code") or pos["code"],
                        market=market or account.market,
                        currency=pos["currency"] or account.base_currency,
                        trade_date=snapshot_date,
                        side="buy",
                        quantity=float(pos["qty"]),
                        price=float(pos["cost_price"]),
                        fee=0.0,
                        tax=0.0,
                        note=TRADE_NOTE,
                        dedup_hash=None,
                    )
                )
                trades_created += 1

            # Mirror semantics: the derived ledger starts from zero, so a buy
            # trade would drive cash negative ("paid today for what we already
            # hold"). Inject per-currency opening cash equal to the live
            # balance PLUS the mirrored position cost in that currency, so the
            # derived cash converges to the real Futu per-currency cash.
            cost_by_ccy: Dict[str, float] = {}
            for pos in positions:
                ccy = pos["currency"] or account.base_currency
                cost_by_ccy[ccy] = cost_by_ccy.get(ccy, 0.0) + float(pos["qty"]) * float(pos["cost_price"])

            opening = dict(funds.get("cash_by_currency") or {})
            for ccy, cost in cost_by_ccy.items():
                opening[ccy] = opening.get(ccy, 0.0) + cost

            for currency, amount in opening.items():
                if abs(amount) < 1e-6:
                    continue
                if amount < 0:
                    # Financing deeper than the position cost — cannot be
                    # represented as opening cash; skip and surface in margin.
                    continue
                session.add(
                    PortfolioCashLedger(
                        account_id=account.id,
                        event_date=snapshot_date,
                        direction="in",
                        amount=float(amount),
                        currency=currency,
                        note=CASH_NOTE_IN,
                    )
                )
                cash_events.append({"currency": currency, "amount": float(amount), "direction": "in"})

        return {"rows_replaced": rows_replaced, "trades_created": trades_created,
                "cash_events": cash_events}
