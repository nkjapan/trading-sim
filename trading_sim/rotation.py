"""Momentum Rotation Engine for simulation-only backtesting.

SAFETY NOTICE: This module is simulation-only. It does not import, connect to,
or call any broker/exchange order API. All fills are synthetic next-bar-open
fills. Account state is local data only.

Strategy: Dual Momentum / Relative Momentum Rotation
- Each rebalance bar: compute lookback returns for risk assets
- Absolute momentum filter: if best risk asset < risk-free rate, go to safe asset
- Relative momentum: pick top_n risk assets by lookback return
- Unfilled top_n slots go to safe_asset
- Execution: signal at bar t close → fill at bar t+1 open (bias-safe)
"""

from __future__ import annotations

import os
from typing import Dict, List, Optional, Tuple

os.environ.setdefault("MPLCONFIGDIR", "/tmp/trading-sim-mpl")
os.environ.setdefault("XDG_CACHE_HOME", "/tmp/trading-sim-cache")

import pandas as pd

from trading_sim.portfolio import (
    MultiAssetPortfolio,
    PortfolioEquityPoint,
    Trade2,
    portfolio_equity_to_frame,
    portfolio_trades_to_frame,
)


class RotationEngine:
    """Momentum-driven dynamic rotation engine.

    Execution model (bias-safe):
    - Momentum signal computed using bar *t* close prices only (lookback ending at t).
    - Pending rebalance orders are executed at bar *t+1* open price.
    - No lookahead bias: close[t] is used only after bar t is complete.

    Args:
        risk_assets: List of 'attack' tickers (e.g. ["SPY", "EFA"]).
        safe_asset: Defensive ticker (e.g. "AGG").
        lookback_days: Momentum lookback period in calendar trading days (~252 = 12mo).
        top_n: Number of top risk assets to hold at any time.
        abs_momentum: If True, apply absolute momentum filter (exclude risk assets
            whose lookback return < risk_free return; those slots go to safe_asset).
        risk_free_symbol: Ticker for the risk-free rate proxy (e.g. "BIL").
            If None, use 0% as the absolute momentum threshold.
        rebalance: Rebalance frequency: "monthly" or "weekly".
        initial_cash: Starting cash balance.
        commission_bps: Commission per trade leg in basis points.
        slippage_bps: Slippage in basis points (buy: +, sell: -).
        rebalance_threshold_pct: Skip a symbol's rebalance if current weight deviation
            from target is less than this percentage (0 = always rebalance).
    """

    def __init__(
        self,
        *,
        risk_assets: List[str],
        safe_asset: str,
        lookback_days: int = 252,
        top_n: int = 1,
        abs_momentum: bool = True,
        risk_free_symbol: Optional[str] = "BIL",
        rebalance: str = "monthly",
        initial_cash: float = 100_000.0,
        commission_bps: float = 1.0,
        slippage_bps: float = 2.0,
        rebalance_threshold_pct: float = 0.0,
    ) -> None:
        if initial_cash <= 0:
            raise ValueError("initial_cash must be positive")
        if rebalance not in {"monthly", "weekly"}:
            raise ValueError("rebalance must be 'monthly' or 'weekly'")
        if top_n < 1:
            raise ValueError("top_n must be >= 1")

        self.risk_assets = list(risk_assets)
        self.safe_asset = safe_asset
        self.lookback_days = int(lookback_days)
        self.top_n = int(top_n)
        self.abs_momentum = bool(abs_momentum)
        self.risk_free_symbol = risk_free_symbol
        self.rebalance = rebalance
        self.initial_cash = float(initial_cash)
        self.commission_bps = float(commission_bps)
        self.slippage_bps = float(slippage_bps)
        self.rebalance_threshold_pct = float(rebalance_threshold_pct)

        # All symbols that appear in the portfolio at various times
        self._all_tracked = list(dict.fromkeys(self.risk_assets + [self.safe_asset]))
        if self.risk_free_symbol and self.risk_free_symbol not in self._all_tracked:
            self._all_tracked_with_rf = self._all_tracked + [self.risk_free_symbol]
        else:
            self._all_tracked_with_rf = self._all_tracked

        self.portfolio = MultiAssetPortfolio(initial_cash)
        self._pending: Dict[str, float] = {}  # symbol -> target quantity
        self._last_rebalance_date: Optional[pd.Timestamp] = None

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    def run(
        self,
        panel: Dict[str, pd.DataFrame],
        momentum_panel: Optional[Dict[str, pd.DataFrame]] = None,
    ) -> MultiAssetPortfolio:
        """Run the rotation simulation over all bars in panel.

        Args:
            panel: Dict[symbol, DataFrame] from build_aligned_panel. Must contain
                all risk_assets, safe_asset, and optionally risk_free_symbol.
                Each DataFrame has open/high/low/close/volume/has_bar columns.
            momentum_panel: Unused (signals computed internally from panel).
                Accepted for API compatibility. Pass None.

        Returns:
            Populated MultiAssetPortfolio.
        """
        first_sym = next(iter(panel))
        common_index = panel[first_sym].index

        for t in common_index:
            self._step(t, panel, common_index)

        return self.portfolio

    # ------------------------------------------------------------------
    # Private step logic
    # ------------------------------------------------------------------

    def _step(
        self,
        t: pd.Timestamp,
        panel: Dict[str, pd.DataFrame],
        common_index: pd.DatetimeIndex,
    ) -> None:
        """Process one bar: fill pending orders at open, record equity, decide next orders."""

        # Step 1: Fill pending orders at bar t OPEN (bias-safe: decided at t-1 close)
        if self._pending:
            self._fill_pending(t, panel)
            self._pending = {}

        # Step 2: Build close prices for all tracked symbols (for mark-to-market)
        close_prices = self._get_close_prices(t, panel)

        # Step 3: Mark to market
        equity = self.portfolio.mark_to_market(close_prices)

        # Step 4: Record equity snapshot
        self._record_equity(t, close_prices, equity)

        # Step 5: Check if this is a rebalance bar
        if self._is_rebalance_bar(t):
            # Compute momentum-based target weights (using only close[t] and lookback history)
            target_weights = self._compute_momentum_weights(t, panel, common_index)
            # Compute target quantities and queue as pending (filled next bar open)
            new_pending = self._compute_target_quantities(target_weights, close_prices, equity)
            if new_pending:
                self._pending = new_pending
            self._last_rebalance_date = pd.Timestamp(t)

    def _get_close_prices(self, t: pd.Timestamp, panel: Dict[str, pd.DataFrame]) -> Dict[str, float]:
        """Get close prices for all held or candidate symbols at bar t."""
        prices: Dict[str, float] = {}
        for sym in self._all_tracked:
            if sym in panel:
                row = panel[sym].loc[t]
                val = float(row["close"])
                if not pd.isna(val):
                    prices[sym] = val
        return prices

    def _record_equity(
        self,
        t: pd.Timestamp,
        close_prices: Dict[str, float],
        equity: float,
    ) -> None:
        """Append PortfolioEquityPoint to equity_curve."""
        symbol_data: Dict[str, Dict[str, float]] = {}
        for sym in self._all_tracked:
            qty = self.portfolio.positions.get(sym, 0.0)
            price = close_prices.get(sym, 0.0)
            mkt_val = qty * price
            symbol_data[sym] = {
                "quantity": qty,
                "close_price": price,
                "market_value": mkt_val,
                "weight": (mkt_val / equity) if equity > 0 else 0.0,
            }
        self.portfolio.equity_curve.append(
            PortfolioEquityPoint(
                timestamp=pd.Timestamp(t).isoformat(),
                cash=float(self.portfolio.cash),
                equity=float(equity),
                symbol_data=symbol_data,
            )
        )

    def _is_rebalance_bar(self, t: pd.Timestamp) -> bool:
        """Return True if bar t should trigger a rebalance decision."""
        t_ts = pd.Timestamp(t)
        if self._last_rebalance_date is None:
            return True
        if self.rebalance == "weekly":
            return t_ts.isocalendar().week != self._last_rebalance_date.isocalendar().week
        # monthly
        return (
            t_ts.month != self._last_rebalance_date.month
            or t_ts.year != self._last_rebalance_date.year
        )

    def _compute_momentum_weights(
        self,
        t: pd.Timestamp,
        panel: Dict[str, pd.DataFrame],
        common_index: pd.DatetimeIndex,
    ) -> Dict[str, float]:
        """Compute target weights based on momentum at bar t.

        Uses ONLY close[t] and close[t-lookback_days] — no future data.
        All computation is done in-bar (bar t close is the latest known price).

        Returns:
            Dict[symbol, weight] summing to 1.0.
        """
        # Find position of t in common_index
        t_loc = common_index.get_loc(t)

        def _lookback_return(sym: str) -> Optional[float]:
            """Return lookback return for sym ending at bar t, or None if insufficient data."""
            if sym not in panel:
                return None
            close_series = panel[sym]["close"]
            # We need at least lookback_days rows before t
            if t_loc < self.lookback_days:
                return None
            past_loc = t_loc - self.lookback_days
            price_now = close_series.iloc[t_loc]
            price_past = close_series.iloc[past_loc]
            if pd.isna(price_now) or pd.isna(price_past) or price_past <= 0:
                return None
            return float(price_now / price_past - 1.0)

        # Compute risk-free return
        rf_return: float = 0.0
        if self.risk_free_symbol and self.abs_momentum:
            rf_ret = _lookback_return(self.risk_free_symbol)
            if rf_ret is not None:
                rf_return = rf_ret

        # Compute momentum returns for all risk assets
        momentum_scores: List[Tuple[str, float]] = []
        for sym in self.risk_assets:
            ret = _lookback_return(sym)
            if ret is not None:
                momentum_scores.append((sym, ret))

        # Absolute momentum filter: only keep risk assets with return > rf_return
        if self.abs_momentum:
            eligible = [(sym, ret) for sym, ret in momentum_scores if ret > rf_return]
        else:
            eligible = momentum_scores

        # Sort eligible by momentum descending and pick top_n
        eligible_sorted = sorted(eligible, key=lambda x: x[1], reverse=True)
        selected = eligible_sorted[: self.top_n]

        # Build target weights
        # Each selected risk asset gets weight = 1/top_n
        # Remaining top_n slots (top_n - len(selected)) -> safe_asset
        # Total = top_n * (1/top_n) = 1.0
        weights: Dict[str, float] = {}
        per_slot = 1.0 / self.top_n

        for sym, _ in selected:
            weights[sym] = weights.get(sym, 0.0) + per_slot

        safe_slots = self.top_n - len(selected)
        if safe_slots > 0:
            weights[self.safe_asset] = weights.get(self.safe_asset, 0.0) + safe_slots * per_slot

        return weights

    def _compute_target_quantities(
        self,
        target_weights: Dict[str, float],
        close_prices: Dict[str, float],
        equity: float,
    ) -> Dict[str, float]:
        """Translate target weights into target quantities, respecting threshold.

        Returns pending dict: symbol -> target_quantity (may include 0 for sell-all).
        """
        if equity <= 0:
            return {}

        pending: Dict[str, float] = {}
        # All symbols we might need to touch: currently held + new targets
        all_syms = set(self.portfolio.positions.keys()) | set(target_weights.keys())

        for sym in all_syms:
            target_weight = target_weights.get(sym, 0.0)
            price = close_prices.get(sym, 0.0)

            if price <= 0:
                if self.portfolio.positions.get(sym, 0.0) > 0:
                    pending[sym] = 0.0  # Liquidate; price unavailable, will skip in fill
                continue

            target_qty = (target_weight * equity) / price
            current_qty = self.portfolio.positions.get(sym, 0.0)
            current_weight = (current_qty * price) / equity if equity > 0 else 0.0

            weight_diff = abs(target_weight - current_weight) * 100.0
            if weight_diff < self.rebalance_threshold_pct:
                continue

            if abs(target_qty - current_qty) > 1e-9:
                pending[sym] = float(target_qty)

        return pending

    def _fill_pending(self, t: pd.Timestamp, panel: Dict[str, pd.DataFrame]) -> None:
        """Execute pending orders at bar t OPEN price. Sells before buys."""
        # Sort: sells first (frees up cash), then buys
        sells = {sym: qty for sym, qty in self._pending.items() if qty < self.portfolio.positions.get(sym, 0.0)}
        buys = {sym: qty for sym, qty in self._pending.items() if sym not in sells}

        for sym, target_qty in {**sells, **buys}.items():
            if sym not in panel:
                continue
            row = panel[sym].loc[t]
            if not bool(row.get("has_bar", False)):
                continue  # No real bar; skip (hold position until next real bar)

            open_price = float(row["open"])
            if pd.isna(open_price) or open_price <= 0:
                continue

            current_qty = self.portfolio.positions.get(sym, 0.0)
            delta_qty = target_qty - current_qty

            if abs(delta_qty) < 1e-9:
                continue

            if delta_qty > 0:
                self._execute_buy(t, sym, delta_qty, open_price, target_qty)
            else:
                self._execute_sell(t, sym, -delta_qty, open_price, target_qty)

    def _execute_buy(
        self,
        t: pd.Timestamp,
        sym: str,
        qty: float,
        open_price: float,
        weight_target: float,
    ) -> None:
        fill_price = open_price * (1.0 + self.slippage_bps / 10_000)
        gross_value = qty * fill_price
        fee = gross_value * (self.commission_bps / 10_000)
        total_cost = gross_value + fee

        if total_cost > self.portfolio.cash + 1e-6:
            affordable_gross = self.portfolio.cash / (1.0 + self.commission_bps / 10_000)
            qty = affordable_gross / fill_price
            if qty < 1e-9:
                return
            gross_value = qty * fill_price
            fee = gross_value * (self.commission_bps / 10_000)
            total_cost = gross_value + fee

        self.portfolio.cash -= total_cost
        prev_qty = self.portfolio.positions.get(sym, 0.0)
        prev_avg = self.portfolio.average_cost.get(sym, 0.0)
        new_qty = prev_qty + qty
        if new_qty > 1e-12:
            self.portfolio.average_cost[sym] = (prev_avg * prev_qty + fill_price * qty) / new_qty
        self.portfolio.positions[sym] = new_qty

        self.portfolio.trade_history.append(
            Trade2(
                timestamp=pd.Timestamp(t).isoformat(),
                symbol=sym,
                side="BUY",
                quantity=float(qty),
                price=float(fill_price),
                gross_value=float(gross_value),
                fee=float(fee),
                cash_after=float(self.portfolio.cash),
                position_after=float(new_qty),
                realized_pnl=0.0,
                weight_target=float(weight_target),
            )
        )

    def _execute_sell(
        self,
        t: pd.Timestamp,
        sym: str,
        qty: float,
        open_price: float,
        weight_target: float,
    ) -> None:
        current_qty = self.portfolio.positions.get(sym, 0.0)
        qty = min(qty, current_qty)
        if qty < 1e-9:
            return

        fill_price = open_price * (1.0 - self.slippage_bps / 10_000)
        gross_value = qty * fill_price
        fee = gross_value * (self.commission_bps / 10_000)
        avg_cost = self.portfolio.average_cost.get(sym, fill_price)
        realized_pnl = (fill_price - avg_cost) * qty - fee

        self.portfolio.cash += gross_value - fee
        new_qty = current_qty - qty
        self.portfolio.positions[sym] = max(new_qty, 0.0)
        if new_qty <= 1e-12:
            self.portfolio.average_cost.pop(sym, None)
            self.portfolio.positions.pop(sym, None)

        self.portfolio.trade_history.append(
            Trade2(
                timestamp=pd.Timestamp(t).isoformat(),
                symbol=sym,
                side="SELL",
                quantity=float(qty),
                price=float(fill_price),
                gross_value=float(gross_value),
                fee=float(fee),
                cash_after=float(self.portfolio.cash),
                position_after=float(max(new_qty, 0.0)),
                realized_pnl=float(realized_pnl),
                weight_target=float(weight_target),
            )
        )
