"""Hybrid Asset Allocation (HAA) strategy engine — simulation-only backtest.

Reference:
    Keller, W.J. (2023). "Hybrid Asset Allocation (HAA)." SSRN 4346906.
    https://ssrn.com/abstract=4346906

SAFETY NOTICE: This module is simulation-only. It does not import, connect to,
or call any broker/exchange order API. All fills are synthetic next-bar-open
fills at the next trading bar after the month-end signal date.

Strategy: HAA "Balanced" variant
- Offensive universe (8): SPY, IWM, VEA, VWO, VNQ, DBC, IEF, TLT
- Defensive universe: BIL, IEF (pick highest 13612 momentum)
- Canary: TIP
- Momentum = 13612W: (r1m + r3m + r6m + r12m) / 4
  where rNm = close[t] / close[t - N_business_days] - 1
  (1m=21bd, 3m=63bd, 6m=126bd, 12m=252bd)
- Monthly rebalance: signal at month-end close, fill at next bar open (bias-safe)
- Risk-off: TIP 13612 <= 0 → 100% best defensive asset
- Risk-on: top-4 offensive by 13612, descending.
  Per-asset absolute filter: if any top-4 has 13612 <= 0, replace its 25% slot
  with best defensive asset.

Execution model (bias-safe):
- Month-end bar t: compute signals using only close[t] and historical closes.
- Next bar t+1: fill at open price.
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

# Lookback periods in business days for the 13612W composite momentum
_LB_1M = 21
_LB_3M = 63
_LB_6M = 126
_LB_12M = 252
# Minimum bars needed to compute any 13612W momentum
_MIN_BARS = _LB_12M + 1


def _compute_13612w(close_series: pd.Series, t_loc: int) -> Optional[float]:
    """Compute 13612W composite momentum for a single symbol at bar index t_loc.

    Args:
        close_series: Full adjusted-close price series (common index).
        t_loc: Integer position of the current bar in close_series.

    Returns:
        (r1m + r3m + r6m + r12m) / 4 as a float, or None if insufficient data.
    """
    if t_loc < _MIN_BARS:
        return None

    price_now = close_series.iloc[t_loc]
    if pd.isna(price_now) or price_now <= 0:
        return None

    def _ret(lookback: int) -> Optional[float]:
        past_loc = t_loc - lookback
        if past_loc < 0:
            return None
        p = close_series.iloc[past_loc]
        if pd.isna(p) or p <= 0:
            return None
        return float(price_now / p - 1.0)

    r1 = _ret(_LB_1M)
    r3 = _ret(_LB_3M)
    r6 = _ret(_LB_6M)
    r12 = _ret(_LB_12M)

    if any(r is None for r in (r1, r3, r6, r12)):
        return None

    return (r1 + r3 + r6 + r12) / 4.0  # type: ignore[operator]


def _is_month_end_bar(t: pd.Timestamp, common_index: pd.DatetimeIndex, t_loc: int) -> bool:
    """Return True if bar t is the last trading bar of its calendar month."""
    if t_loc >= len(common_index) - 1:
        return True  # last bar in entire series
    next_bar = common_index[t_loc + 1]
    return next_bar.month != t.month or next_bar.year != t.year


# ---------------------------------------------------------------------------
# Shared target-weight logic (used by BOTH backtest engine and live trader)
# ---------------------------------------------------------------------------


def compute_haa_targets(
    close_panel: Dict[str, pd.Series],
    *,
    offensive: List[str],
    defensive: List[str],
    canary: str,
    top_n: int = 4,
    leverage: float = 1.0,
) -> Dict[str, float]:
    """Compute HAA target weights at the *last* bar of the provided close history.

    This is the single source of truth for the HAA allocation decision, shared
    by the backtest engine (``HAAEngine``) and the live paper trader
    (``haa_papertrade``). It is a pure function: it looks only at the adjusted
    close history up to and including the final row of each series (no
    look-ahead) and returns the target weight dict for that month-end.

    Args:
        close_panel: Dict[symbol, pd.Series] of dividend/split-adjusted close
            prices. Each series must share a common DatetimeIndex and end at the
            decision bar *t* (the caller is responsible for slicing so the last
            element is bar t — anything after t must be excluded). Series may be
            shorter than _MIN_BARS, in which case insufficient-history rules apply.
        offensive: Offensive (risk-on) tickers.
        defensive: Defensive (risk-off) tickers. Best 13612W wins.
        canary: Canary ticker (e.g. "TIP"). When its 13612W <= 0, go fully defensive.
        top_n: Number of offensive slots (default 4 per HAA Balanced).
        leverage: Gross exposure multiplier applied to the unlevered weights.
            Default 1.0 returns weights summing to 1.0. With leverage > 1.0 the
            returned weights sum to ``leverage`` (the backtest engine instead
            keeps leverage=1.0 here and applies leverage when sizing quantities,
            so both paths produce identical exposure).

    Returns:
        Dict[symbol, weight]. Unlevered weights sum to 1.0 (or {} if the canary
        has insufficient history). Multiplied by ``leverage`` if leverage != 1.0.
    """

    # t_loc is the position of the final (decision) bar within each series.
    def mom(sym: str) -> Optional[float]:
        if sym not in close_panel:
            return None
        s = close_panel[sym]
        if len(s) == 0:
            return None
        return _compute_13612w(s, len(s) - 1)

    # --- Canary check ---
    canary_mom = mom(canary)
    if canary_mom is None:
        # Insufficient history — caller decides (stay in cash / first defensive).
        return {}

    # --- Best defensive asset ---
    def best_defensive() -> str:
        """Pick defensive asset with highest 13612W momentum (or first if tied/None)."""
        best_sym = defensive[0]
        best_val: float = float("-inf")
        for sym in defensive:
            m = mom(sym)
            if m is not None and m > best_val:
                best_val = m
                best_sym = sym
        return best_sym

    weights: Dict[str, float] = {}

    # --- Risk-off path: canary 13612 <= 0 ---
    if canary_mom <= 0:
        safe = best_defensive()
        weights = {safe: 1.0}
    else:
        # --- Risk-on path ---
        scores: List[Tuple[str, float]] = []
        for sym in offensive:
            m = mom(sym)
            if m is not None:
                scores.append((sym, m))

        scores_sorted = sorted(scores, key=lambda x: x[1], reverse=True)
        top_candidates = scores_sorted[:top_n]

        safe_sym = best_defensive()
        per_slot = 1.0 / top_n

        for sym, score in top_candidates:
            if score <= 0:
                # Per-asset absolute filter: redirect this slot to best defensive.
                weights[safe_sym] = weights.get(safe_sym, 0.0) + per_slot
            else:
                weights[sym] = weights.get(sym, 0.0) + per_slot

        # Any unfilled slots (if len(top_candidates) < top_n) go to defensive.
        unfilled = top_n - len(top_candidates)
        if unfilled > 0:
            weights[safe_sym] = weights.get(safe_sym, 0.0) + unfilled * per_slot

    if leverage != 1.0:
        weights = {sym: w * leverage for sym, w in weights.items()}

    return weights


class HAAEngine:
    """HAA "Balanced" monthly rotation engine.

    Execution model (bias-safe):
    - Month-end bar: compute 13612W momentum using only close prices up to bar t.
    - Pending orders are filled at the NEXT bar's open price.
    - No look-ahead: close[t] is only used after bar t is complete.

    Args:
        offensive: List of offensive (risk-on) ticker symbols.
        defensive: List of defensive (risk-off) ticker symbols. Best 13612W wins.
        canary: Single canary ticker. When canary 13612W <= 0, go fully defensive.
        top_n: Number of offensive slots (default 4 per HAA Balanced).
        initial_cash: Starting cash balance.
        commission_bps: One-way commission in basis points.
        slippage_bps: Slippage in basis points (buy: +, sell: -).
        leverage: Gross exposure multiplier. 1.0 = unlevered (default). >1.0 allows
            cash to go negative (borrowed). Target market value of all holdings =
            leverage * equity. Monthly rebalance applies leverage at each signal bar.
        borrow_rate_annual: Annual borrow cost rate applied on negative cash daily
            (cash < 0). Default 5% p.a. Only meaningful when leverage > 1.0.
    """

    def __init__(
        self,
        *,
        offensive: List[str],
        defensive: List[str],
        canary: str,
        top_n: int = 4,
        initial_cash: float = 100_000.0,
        commission_bps: float = 1.0,
        slippage_bps: float = 2.0,
        leverage: float = 1.0,
        borrow_rate_annual: float = 0.05,
    ) -> None:
        if initial_cash <= 0:
            raise ValueError("initial_cash must be positive")
        if top_n < 1:
            raise ValueError("top_n must be >= 1")
        if leverage < 0:
            raise ValueError("leverage must be non-negative")

        self.offensive = list(offensive)
        self.defensive = list(defensive)
        self.canary = canary
        self.top_n = int(top_n)
        self.initial_cash = float(initial_cash)
        self.commission_bps = float(commission_bps)
        self.slippage_bps = float(slippage_bps)
        self.leverage = float(leverage)
        self.borrow_rate_annual = float(borrow_rate_annual)
        self._borrow_rate_daily = self.borrow_rate_annual / 252.0

        # All symbols the engine may ever hold
        self._all_symbols: List[str] = list(
            dict.fromkeys(self.offensive + self.defensive + [self.canary])
        )

        self.portfolio = MultiAssetPortfolio(initial_cash)
        self._pending: Dict[str, float] = {}  # symbol -> target quantity
        self._last_rebalance_date: Optional[pd.Timestamp] = None
        self._wiped_out: bool = False

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    def run(self, panel: Dict[str, pd.DataFrame]) -> MultiAssetPortfolio:
        """Run HAA simulation over all bars in panel.

        Args:
            panel: Dict[symbol, DataFrame] from build_aligned_panel(auto_adjust=True).
                Each DataFrame must have open/high/low/close/volume/has_bar columns
                with a shared DatetimeIndex. The close column must be dividend- and
                split-adjusted (total-return prices) for correct momentum computation.

        Returns:
            Populated MultiAssetPortfolio with equity_curve and trade_history.
        """
        first_sym = next(iter(panel))
        common_index: pd.DatetimeIndex = panel[first_sym].index

        for t_loc, t in enumerate(common_index):
            self._step(t, t_loc, panel, common_index)

        # Attach wipeout flag to portfolio for caller inspection
        self.portfolio.wiped_out = self._wiped_out  # type: ignore[attr-defined]
        return self.portfolio

    # ------------------------------------------------------------------
    # Private step logic
    # ------------------------------------------------------------------

    def _step(
        self,
        t: pd.Timestamp,
        t_loc: int,
        panel: Dict[str, pd.DataFrame],
        common_index: pd.DatetimeIndex,
    ) -> None:
        """Process one bar: fill pending orders at open, record equity, decide next orders."""

        # If already wiped out, just record zero equity and skip everything
        if self._wiped_out:
            close_prices = self._get_close_prices(t, panel)
            self._record_equity(t, close_prices, 0.0)
            return

        # 1. Fill pending orders at bar t OPEN (bias-safe: decided at t-1 close)
        if self._pending:
            self._fill_pending(t, panel)
            self._pending = {}

        # 2. Apply daily borrow cost on negative cash (leverage > 1.0 creates borrowed cash)
        if self.portfolio.cash < 0:
            self.portfolio.cash -= abs(self.portfolio.cash) * self._borrow_rate_daily

        # 3. Close prices for all tracked symbols (ffill already applied in panel)
        close_prices = self._get_close_prices(t, panel)

        # 4. Mark-to-market at close
        equity = self.portfolio.mark_to_market(close_prices)

        # 5. Wipeout check: if equity <= 0 flatten all positions and stop trading
        if equity <= 0:
            self._wiped_out = True
            # Force-liquidate all positions at close (best effort)
            for sym in list(self.portfolio.positions.keys()):
                self.portfolio.positions[sym] = 0.0
                self.portfolio.average_cost.pop(sym, None)
            self.portfolio.positions.clear()
            self.portfolio.cash = 0.0
            equity = 0.0
            self._record_equity(t, close_prices, 0.0)
            return

        # 6. Record equity snapshot
        self._record_equity(t, close_prices, equity)

        # 7. Rebalance only on month-end bars
        if not _is_month_end_bar(t, common_index, t_loc):
            return

        # 8. Compute HAA target weights using only data up to bar t_loc
        target_weights = self._compute_haa_weights(t_loc, panel)

        # 9. Translate weights to target quantities and queue as pending
        # With leverage: target dollar value of positions = leverage * equity
        if target_weights:
            new_pending = self._compute_target_quantities(target_weights, close_prices, equity)
            if new_pending:
                self._pending = new_pending
            self._last_rebalance_date = pd.Timestamp(t)

    def _get_close_prices(self, t: pd.Timestamp, panel: Dict[str, pd.DataFrame]) -> Dict[str, float]:
        prices: Dict[str, float] = {}
        for sym in self._all_symbols:
            if sym in panel:
                val = panel[sym].loc[t, "close"]
                if not pd.isna(val):
                    prices[sym] = float(val)
        return prices

    def _record_equity(
        self,
        t: pd.Timestamp,
        close_prices: Dict[str, float],
        equity: float,
    ) -> None:
        symbol_data: Dict[str, Dict[str, float]] = {}
        for sym in self._all_symbols:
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

    def _compute_haa_weights(
        self,
        t_loc: int,
        panel: Dict[str, pd.DataFrame],
    ) -> Dict[str, float]:
        """Compute HAA target weights at bar t_loc using only historical closes.

        Delegates to the shared pure ``compute_haa_targets`` so the backtest and
        the live paper trader use byte-for-byte identical allocation logic.
        Leverage is intentionally NOT applied here (passed as 1.0); the engine
        applies leverage downstream in ``_compute_target_quantities`` when sizing
        quantities, preserving the established backtest behaviour.

        Returns:
            Dict[symbol, weight] summing to 1.0.
        """
        # Slice each close series to [.. t_loc] (inclusive) so the final element
        # is the decision bar t. No look-ahead beyond t.
        close_panel: Dict[str, pd.Series] = {
            sym: panel[sym]["close"].iloc[: t_loc + 1]
            for sym in panel
        }
        return compute_haa_targets(
            close_panel,
            offensive=self.offensive,
            defensive=self.defensive,
            canary=self.canary,
            top_n=self.top_n,
            leverage=1.0,
        )

    def _compute_target_quantities(
        self,
        target_weights: Dict[str, float],
        close_prices: Dict[str, float],
        equity: float,
    ) -> Dict[str, float]:
        """Translate target weights into target quantities.

        With leverage > 1.0, the target dollar value allocated to each asset is
        scaled by the leverage factor, so total position value = leverage * equity.
        Negative cash (borrowing) naturally results when leverage > 1.0.
        """
        if equity <= 0:
            return {}

        # Leveraged equity: the total notional to deploy across all assets
        leveraged_equity = equity * self.leverage

        pending: Dict[str, float] = {}
        all_syms = set(self.portfolio.positions.keys()) | set(target_weights.keys())

        for sym in all_syms:
            target_weight = target_weights.get(sym, 0.0)
            price = close_prices.get(sym, 0.0)

            if price <= 0:
                if self.portfolio.positions.get(sym, 0.0) > 0:
                    pending[sym] = 0.0  # liquidate
                continue

            target_qty = (target_weight * leveraged_equity) / price
            current_qty = self.portfolio.positions.get(sym, 0.0)

            if abs(target_qty - current_qty) > 1e-9:
                pending[sym] = float(target_qty)

        return pending

    def _fill_pending(self, t: pd.Timestamp, panel: Dict[str, pd.DataFrame]) -> None:
        """Execute pending orders at bar t OPEN. Sells before buys (frees cash first)."""
        sells = {
            sym: qty
            for sym, qty in self._pending.items()
            if qty < self.portfolio.positions.get(sym, 0.0)
        }
        buys = {sym: qty for sym, qty in self._pending.items() if sym not in sells}

        for sym, target_qty in {**sells, **buys}.items():
            if sym not in panel:
                continue
            row = panel[sym].loc[t]
            if not bool(row.get("has_bar", False)):
                continue  # no real bar on this date; skip fill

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

        # When leverage == 1.0 (unlevered), cap buy at available cash (original behaviour).
        # When leverage > 1.0, we allow cash to go negative (borrowing).
        if self.leverage <= 1.0 and total_cost > self.portfolio.cash + 1e-6:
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


# ---------------------------------------------------------------------------
# Convenience entry point
# ---------------------------------------------------------------------------


def run_haa(
    panel: Dict[str, pd.DataFrame],
    *,
    offensive: List[str],
    defensive: List[str],
    canary: str,
    top_n: int = 4,
    initial_cash: float = 100_000.0,
    commission_bps: float = 1.0,
    slippage_bps: float = 2.0,
    leverage: float = 1.0,
    borrow_rate_annual: float = 0.05,
) -> MultiAssetPortfolio:
    """Build an HAAEngine and run it over panel. Returns the populated MultiAssetPortfolio.

    Args:
        panel: Dict[symbol, DataFrame] with adjusted close prices (auto_adjust=True).
        offensive: List of offensive ETF tickers.
        defensive: List of defensive ETF tickers.
        canary: Canary ticker (e.g. "TIP").
        top_n: Number of offensive slots (default 4).
        initial_cash: Starting capital.
        commission_bps: One-way commission in basis points.
        slippage_bps: Slippage in basis points.
        leverage: Gross exposure multiplier (default 1.0 = unlevered). When > 1.0,
            total position value = leverage * equity; cash may go negative (borrowing).
        borrow_rate_annual: Annual borrow cost on negative cash (default 5% p.a.).

    Returns:
        MultiAssetPortfolio with equity_curve and trade_history populated.
    """
    engine = HAAEngine(
        offensive=offensive,
        defensive=defensive,
        canary=canary,
        top_n=top_n,
        initial_cash=initial_cash,
        commission_bps=commission_bps,
        slippage_bps=slippage_bps,
        leverage=leverage,
        borrow_rate_annual=borrow_rate_annual,
    )
    return engine.run(panel)
