"""Multi-asset portfolio engine for simulation-only backtesting.

SAFETY NOTICE: This module is simulation-only. It does not import, connect to,
or call any broker/exchange order API. All fills are synthetic next-bar-open
fills. Account state is local data only.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------


@dataclass
class Trade2:
    """A completed (or partial) rebalance event for a single symbol."""

    timestamp: str
    symbol: str
    side: str          # "BUY" or "SELL"
    quantity: float    # fractional shares allowed
    price: float       # fill price (slippage-adjusted)
    gross_value: float
    fee: float
    cash_after: float
    position_after: float
    realized_pnl: float
    weight_target: float  # effective target weight for this trade


@dataclass
class PortfolioEquityPoint:
    """Equity snapshot after each bar."""

    timestamp: str
    cash: float
    equity: float
    # Per-symbol holdings: symbol -> (quantity, close_price, market_value)
    # Stored as a flat dict for easy DataFrame expansion.
    symbol_data: Dict[str, Dict[str, float]] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Multi-asset portfolio state
# ---------------------------------------------------------------------------


class MultiAssetPortfolio:
    """Cash + fractional-share multi-symbol portfolio."""

    def __init__(self, initial_cash: float) -> None:
        self.initial_cash: float = float(initial_cash)
        self.cash: float = float(initial_cash)
        self.positions: Dict[str, float] = {}       # symbol -> quantity
        self.average_cost: Dict[str, float] = {}    # symbol -> avg fill price
        self.trade_history: List[Trade2] = []
        self.equity_curve: List[PortfolioEquityPoint] = []

    def mark_to_market(self, prices: Dict[str, float]) -> float:
        """Return total portfolio equity: cash + sum of position market values."""
        position_value = sum(
            self.positions.get(sym, 0.0) * price
            for sym, price in prices.items()
        )
        return float(self.cash + position_value)


# ---------------------------------------------------------------------------
# Multi-asset simulation engine
# ---------------------------------------------------------------------------

_REBALANCE_MODES = frozenset({"none", "daily", "weekly", "monthly"})


class MultiAssetEngine:
    """Bias-safe multi-asset rebalancing engine.

    Execution model (bias-safe):
    - Signal/rebalance decision is made using bar *t* close data.
    - The resulting pending orders are executed at bar *t+1* open price.
    - This is identical to the single-asset SimulationEngine convention.

    Args:
        initial_cash: Starting cash balance.
        target_weights: Dict[symbol, float] summing to <= 1.0.
        commission_bps: Commission in basis points per trade leg.
        slippage_bps: Slippage in basis points (buy: +, sell: -).
        rebalance: One of "none", "daily", "weekly", "monthly".
        rebalance_threshold_pct: Skip rebalance for a symbol if current weight
            vs target weight deviation < this value (absolute %).
    """

    def __init__(
        self,
        *,
        initial_cash: float,
        target_weights: Dict[str, float],
        commission_bps: float = 1.0,
        slippage_bps: float = 2.0,
        rebalance: str = "monthly",
        rebalance_threshold_pct: float = 0.0,
    ) -> None:
        if initial_cash <= 0:
            raise ValueError("initial_cash must be positive")
        if rebalance not in _REBALANCE_MODES:
            raise ValueError(f"rebalance must be one of {sorted(_REBALANCE_MODES)}")
        total_weight = sum(target_weights.values())
        if total_weight > 1.0 + 1e-9:
            raise ValueError(f"target_weights sum {total_weight:.4f} exceeds 1.0")
        if commission_bps < 0 or slippage_bps < 0:
            raise ValueError("commission_bps and slippage_bps must be non-negative")

        self.initial_cash = float(initial_cash)
        self.target_weights = {sym: float(w) for sym, w in target_weights.items()}
        self.commission_bps = float(commission_bps)
        self.slippage_bps = float(slippage_bps)
        self.rebalance = rebalance
        self.rebalance_threshold_pct = float(rebalance_threshold_pct)

        self.portfolio = MultiAssetPortfolio(initial_cash)
        # pending: symbol -> target_quantity (float)
        self._pending: Dict[str, float] = {}
        # Track last signals to detect changes for "none" mode
        self._last_signals: Dict[str, int] = {}
        self._last_rebalance_date: Optional[pd.Timestamp] = None

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    def run(
        self,
        panel: Dict[str, pd.DataFrame],
        signals: Dict[str, pd.Series],
    ) -> MultiAssetPortfolio:
        """Run simulation over all bars in the panel.

        Args:
            panel: Dict[symbol, DataFrame] with aligned common index. Each
                DataFrame must have open/high/low/close/volume columns plus a
                ``has_bar`` boolean column. All DataFrames share the same index.
            signals: Dict[symbol, Series] aligned to the common index.
                Values are 0 (flat) or 1 (hold). Missing symbols treated as 0.

        Returns:
            Populated MultiAssetPortfolio.
        """
        symbols = list(self.target_weights.keys())

        # Build common_index from first symbol's DataFrame
        first_sym = next(iter(panel))
        common_index = panel[first_sym].index

        # Align signals to common index
        aligned_signals: Dict[str, pd.Series] = {}
        for sym in symbols:
            if sym in signals:
                aligned_signals[sym] = signals[sym].reindex(common_index).fillna(0).astype(int)
            else:
                aligned_signals[sym] = pd.Series(0, index=common_index, dtype=int)

        for t in common_index:
            self._step(t, panel, aligned_signals, symbols)

        return self.portfolio

    # ------------------------------------------------------------------
    # Private step logic
    # ------------------------------------------------------------------

    def _step(
        self,
        t: pd.Timestamp,
        panel: Dict[str, pd.DataFrame],
        signals: Dict[str, pd.Series],
        symbols: List[str],
    ) -> None:
        """Process one bar: fill pending orders at open, then record equity and decide next orders."""

        # 1. Fill pending orders at bar t open (bias-safe: orders decided at t-1 close)
        if self._pending:
            self._fill_pending(t, panel)
            self._pending = {}

        # 2. Get current close prices for mark-to-market (use ffilled close)
        close_prices: Dict[str, float] = {}
        for sym in symbols:
            if sym in panel:
                row = panel[sym].loc[t]
                close_prices[sym] = float(row["close"]) if not pd.isna(row["close"]) else 0.0

        # 3. Mark to market at close
        equity = self.portfolio.mark_to_market(close_prices)

        # 4. Record equity snapshot
        symbol_data: Dict[str, Dict[str, float]] = {}
        for sym in symbols:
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

        # 5. Determine if this is a rebalance bar
        current_signals = {sym: int(signals[sym].loc[t]) for sym in symbols}
        is_rebalance = self._is_rebalance_bar(t, current_signals)

        if is_rebalance:
            # Compute target quantities based on effective weights
            new_pending = self._compute_targets(current_signals, close_prices, equity)
            if new_pending:
                self._pending = new_pending

        # 6. Always update last signal state
        self._last_signals = current_signals
        if is_rebalance and equity > 0:
            self._last_rebalance_date = pd.Timestamp(t)

    def _fill_pending(self, t: pd.Timestamp, panel: Dict[str, pd.DataFrame]) -> None:
        """Execute pending orders at bar t open price for symbols with has_bar=True."""

        for sym, target_qty in self._pending.items():
            if sym not in panel:
                continue
            row = panel[sym].loc[t]
            if not bool(row.get("has_bar", False)):
                # No real bar; skip fill (will remain in position until next real bar)
                continue

            open_price = float(row["open"])
            if pd.isna(open_price) or open_price <= 0:
                continue

            current_qty = self.portfolio.positions.get(sym, 0.0)
            delta_qty = target_qty - current_qty

            if abs(delta_qty) < 1e-9:
                continue

            if delta_qty > 0:
                self._execute_buy(t, sym, delta_qty, open_price, target_qty / (sum(self.target_weights.values()) or 1.0))
            else:
                self._execute_sell(t, sym, -delta_qty, open_price, target_qty / (sum(self.target_weights.values()) or 1.0))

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
            # Scale down to available cash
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

    def _compute_targets(
        self,
        current_signals: Dict[str, int],
        close_prices: Dict[str, float],
        equity: float,
    ) -> Dict[str, float]:
        """Compute target quantities for all symbols, respecting threshold."""

        if equity <= 0:
            return {}

        pending: Dict[str, float] = {}
        for sym, base_weight in self.target_weights.items():
            sig = current_signals.get(sym, 0)
            effective_weight = base_weight * sig  # 0 if signal=0

            price = close_prices.get(sym, 0.0)
            if price <= 0:
                target_qty = 0.0
            else:
                target_value = effective_weight * equity
                target_qty = target_value / price

            current_qty = self.portfolio.positions.get(sym, 0.0)
            current_value = current_qty * price
            current_weight = current_value / equity if equity > 0 else 0.0

            weight_diff = abs(effective_weight - current_weight) * 100  # as %
            if weight_diff < self.rebalance_threshold_pct:
                continue  # within threshold, skip

            # Only add to pending if target differs meaningfully from current
            if abs(target_qty - current_qty) > 1e-9:
                pending[sym] = float(target_qty)

        return pending

    def _is_rebalance_bar(self, t: pd.Timestamp, current_signals: Dict[str, int]) -> bool:
        """Return True if this bar should trigger a rebalance evaluation."""

        t_ts = pd.Timestamp(t)

        if self.rebalance == "daily":
            return True

        if self.rebalance == "none":
            # Rebalance only on first bar or when signal changes
            if self._last_rebalance_date is None:
                return True
            signal_changed = any(
                current_signals.get(sym, 0) != self._last_signals.get(sym, 0)
                for sym in self.target_weights
            )
            return signal_changed

        if self.rebalance == "weekly":
            if self._last_rebalance_date is None:
                return True
            return t_ts.isocalendar().week != self._last_rebalance_date.isocalendar().week

        if self.rebalance == "monthly":
            if self._last_rebalance_date is None:
                return True
            return t_ts.month != self._last_rebalance_date.month or t_ts.year != self._last_rebalance_date.year

        return False

    # ------------------------------------------------------------------
    # State persistence
    # ------------------------------------------------------------------

    def to_state(self) -> Dict[str, Any]:
        """Serialize engine state to a JSON-safe dict for local persistence."""

        last_rb = (
            self._last_rebalance_date.isoformat()
            if self._last_rebalance_date is not None
            else None
        )
        return {
            "initial_cash": self.initial_cash,
            "target_weights": self.target_weights,
            "commission_bps": self.commission_bps,
            "slippage_bps": self.slippage_bps,
            "rebalance": self.rebalance,
            "rebalance_threshold_pct": self.rebalance_threshold_pct,
            "_pending": self._pending,
            "_last_signals": self._last_signals,
            "_last_rebalance_date": last_rb,
            "portfolio": {
                "initial_cash": self.portfolio.initial_cash,
                "cash": self.portfolio.cash,
                "positions": self.portfolio.positions,
                "average_cost": self.portfolio.average_cost,
                "trade_history": [asdict(t) for t in self.portfolio.trade_history],
                "equity_curve": [asdict(p) for p in self.portfolio.equity_curve],
            },
        }

    @classmethod
    def from_state(cls, state: Dict[str, Any]) -> "MultiAssetEngine":
        """Restore engine from a dict produced by ``to_state``."""

        engine = cls(
            initial_cash=float(state["initial_cash"]),
            target_weights={k: float(v) for k, v in state["target_weights"].items()},
            commission_bps=float(state.get("commission_bps", 1.0)),
            slippage_bps=float(state.get("slippage_bps", 2.0)),
            rebalance=str(state.get("rebalance", "monthly")),
            rebalance_threshold_pct=float(state.get("rebalance_threshold_pct", 0.0)),
        )
        # Restore internal mutable state
        engine._pending = {k: float(v) for k, v in state.get("_pending", {}).items()}
        engine._last_signals = {k: int(v) for k, v in state.get("_last_signals", {}).items()}
        lrd = state.get("_last_rebalance_date")
        engine._last_rebalance_date = pd.Timestamp(lrd) if lrd is not None else None

        # Restore portfolio
        p = state["portfolio"]
        engine.portfolio.initial_cash = float(p["initial_cash"])
        engine.portfolio.cash = float(p["cash"])
        engine.portfolio.positions = {k: float(v) for k, v in p.get("positions", {}).items()}
        engine.portfolio.average_cost = {k: float(v) for k, v in p.get("average_cost", {}).items()}
        engine.portfolio.trade_history = [Trade2(**d) for d in p.get("trade_history", [])]
        engine.portfolio.equity_curve = [
            PortfolioEquityPoint(**d) for d in p.get("equity_curve", [])
        ]
        return engine

    # ------------------------------------------------------------------
    # Incremental advance (for paper trading)
    # ------------------------------------------------------------------

    def advance(
        self,
        panel: Dict[str, pd.DataFrame],
        signals: Dict[str, pd.Series],
        *,
        since: Optional[pd.Timestamp] = None,
    ) -> Optional[pd.Timestamp]:
        """Process only bars after *since*, updating internal state incrementally.

        This mirrors the single-asset papertrade.py "new bars only" pattern.
        Callers should exclude the most-recent unconfirmed bar (e.g. the current
        incomplete daily bar) before passing panel in.

        Args:
            panel: Aligned panel dict (same format as ``run``).
            signals: Dict[symbol, Series] aligned to the panel index.
            since: Only process bars with timestamp > since. If None, process all.

        Returns:
            The last processed pd.Timestamp, or None if no bars were processed.
        """
        symbols = list(self.target_weights.keys())

        first_sym = next(iter(panel))
        common_index = panel[first_sym].index

        # Align signals to common index (same logic as run())
        aligned_signals: Dict[str, pd.Series] = {}
        for sym in symbols:
            if sym in signals:
                aligned_signals[sym] = signals[sym].reindex(common_index).fillna(0).astype(int)
            else:
                aligned_signals[sym] = pd.Series(0, index=common_index, dtype=int)

        last_t: Optional[pd.Timestamp] = None
        for t in common_index:
            if since is not None and pd.Timestamp(t) <= since:
                continue
            self._step(t, panel, aligned_signals, symbols)
            last_t = pd.Timestamp(t)

        return last_t


# ---------------------------------------------------------------------------
# Module-level persistence helpers (mirrors engine.py save_state/load_state)
# ---------------------------------------------------------------------------


def save_portfolio_state(engine: "MultiAssetEngine", path: Path) -> None:
    """Persist MultiAssetEngine state as local JSON."""

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(engine.to_state(), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def load_portfolio_state(path: Path) -> "MultiAssetEngine":
    """Load MultiAssetEngine state from local JSON."""

    path = Path(path)
    return MultiAssetEngine.from_state(json.loads(path.read_text(encoding="utf-8")))


# ---------------------------------------------------------------------------
# DataFrame conversion helpers
# ---------------------------------------------------------------------------


def portfolio_equity_to_frame(points: List[PortfolioEquityPoint]) -> pd.DataFrame:
    """Convert equity curve to a DataFrame with timestamp/cash/equity + weight columns."""

    if not points:
        return pd.DataFrame(columns=["timestamp", "cash", "equity"])

    rows = []
    for pt in points:
        row: Dict = {
            "timestamp": pt.timestamp,
            "cash": pt.cash,
            "equity": pt.equity,
        }
        for sym, data in pt.symbol_data.items():
            row[f"weight_{sym}"] = data.get("weight", 0.0)
            row[f"qty_{sym}"] = data.get("quantity", 0.0)
        rows.append(row)

    df = pd.DataFrame(rows)
    df["timestamp"] = pd.to_datetime(df["timestamp"])
    return df


def portfolio_trades_to_frame(trades: List[Trade2]) -> pd.DataFrame:
    """Convert trade history to a DataFrame including symbol column."""

    if not trades:
        return pd.DataFrame(
            columns=[
                "timestamp", "symbol", "side", "quantity", "price",
                "gross_value", "fee", "cash_after", "position_after",
                "realized_pnl", "weight_target",
            ]
        )

    rows = []
    for t in trades:
        rows.append(
            {
                "timestamp": t.timestamp,
                "symbol": t.symbol,
                "side": t.side,
                "quantity": t.quantity,
                "price": t.price,
                "gross_value": t.gross_value,
                "fee": t.fee,
                "cash_after": t.cash_after,
                "position_after": t.position_after,
                "realized_pnl": t.realized_pnl,
                "weight_target": t.weight_target,
            }
        )
    df = pd.DataFrame(rows)
    df["timestamp"] = pd.to_datetime(df["timestamp"])
    return df
