"""Live (paper) HAA trader — simulation-only continuous execution.

SAFETY NOTICE: This command NEVER places real orders. It polls yfinance for
adjusted (total-return) prices, runs the SAME HAA allocation logic used by the
backtest (``trading_sim.haa.compute_haa_targets``), and persists a *virtual*
portfolio (cash / positions / trades / equity curve) to a local JSON file only.

No real orders, no broker connections, no API keys, no order submission.

This is the live-execution counterpart of ``haa_backtest.py``: instead of
sweeping a full historical panel, it processes one confirmed bar at a time on
each poll, rebalancing monthly exactly as the backtest does. Because HAA needs
dividend/split-adjusted momentum, it requires real adjusted market data —
synthetic data is not supported.

Usage:
    python -m trading_sim.haa_papertrade --once
    python -m trading_sim.haa_papertrade --interval-seconds 3600
    python -m trading_sim.haa_papertrade --config configs/haa_balanced_growth_lev.yaml
"""

from __future__ import annotations

import argparse
import os
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional

os.environ.setdefault("MPLCONFIGDIR", "/tmp/trading-sim-mpl")
os.environ.setdefault("XDG_CACHE_HOME", "/tmp/trading-sim-cache")

import json

import pandas as pd

from trading_sim.config import load_yaml_config
from trading_sim.haa import compute_haa_targets
from trading_sim.panel import build_aligned_panel
from trading_sim.portfolio import (
    MultiAssetPortfolio,
    PortfolioEquityPoint,
    Trade2,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]

# Default warmup window: 13612W needs ~252 trading days; ~600 calendar days of
# lookback comfortably covers ~420 trading days even across holidays/weekends.
_DEFAULT_WARMUP_DAYS = 600


# ---------------------------------------------------------------------------
# Live HAA trader (virtual portfolio + shared allocation logic)
# ---------------------------------------------------------------------------


class HAALiveTrader:
    """Stateful, incrementally-advancing virtual HAA portfolio.

    Mirrors the backtest engine's economics (next-decision monthly rebalance,
    commission/slippage, leverage with negative cash + daily borrow cost) but
    is driven one confirmed bar at a time and persists to JSON between polls.

    Unlike the backtest (which fills at the *next* bar's open), the live trader
    fills the monthly rebalance at the decision bar's close. This is the correct
    convention for live polling: when a month-end confirmed bar arrives we act on
    it immediately at the last known (close) price rather than waiting a day.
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

        self._all_symbols: List[str] = list(
            dict.fromkeys(self.offensive + self.defensive + [self.canary])
        )

        self.portfolio = MultiAssetPortfolio(initial_cash)
        self.last_rebalance_month: Optional[str] = None  # "YYYY-MM"
        self.last_processed: Optional[str] = None  # ISO timestamp
        self.current_regime: str = "n/a"

    # ------------------------------------------------------------------
    # Incremental advance
    # ------------------------------------------------------------------

    def advance(
        self,
        panel: Dict[str, pd.DataFrame],
        common_index: pd.DatetimeIndex,
    ) -> Optional[pd.Timestamp]:
        """Process all confirmed bars newer than ``last_processed``.

        Args:
            panel: Aligned adjusted-price panel (auto_adjust=True), with the
                most-recent unconfirmed bar already excluded by the caller.
            common_index: The panel's common DatetimeIndex.

        Returns:
            The last processed timestamp, or None if nothing new was processed.
        """
        since = pd.Timestamp(self.last_processed) if self.last_processed else None
        last_t: Optional[pd.Timestamp] = None

        for t_loc, t in enumerate(common_index):
            if since is not None and pd.Timestamp(t) <= since:
                continue
            self._step(t, t_loc, panel)
            last_t = pd.Timestamp(t)

        if last_t is not None:
            self.last_processed = last_t.isoformat()
        return last_t

    def _step(
        self,
        t: pd.Timestamp,
        t_loc: int,
        panel: Dict[str, pd.DataFrame],
    ) -> None:
        # 1. Daily borrow cost on negative cash (leverage > 1.0 creates borrowing).
        if self.portfolio.cash < 0:
            self.portfolio.cash -= abs(self.portfolio.cash) * (self.borrow_rate_annual / 252.0)

        # 2. Close prices at bar t.
        close_prices = self._close_prices(t, panel)

        # 3. Mark-to-market.
        equity = self.portfolio.mark_to_market(close_prices)

        # 4. Month-change detection drives the rebalance.
        month_key = f"{t.year:04d}-{t.month:02d}"
        is_rebalance = self.last_rebalance_month != month_key

        if is_rebalance and equity > 0:
            self._rebalance(t, t_loc, panel, close_prices, equity)
            self.last_rebalance_month = month_key
            # Re-mark after trades so the recorded snapshot reflects new holdings.
            equity = self.portfolio.mark_to_market(close_prices)

        # 5. Record equity snapshot at close.
        self._record_equity(t, close_prices, equity)

    def _rebalance(
        self,
        t: pd.Timestamp,
        t_loc: int,
        panel: Dict[str, pd.DataFrame],
        close_prices: Dict[str, float],
        equity: float,
    ) -> None:
        # Shared allocation logic — identical to the backtest. Slice to t (incl).
        close_panel = {
            sym: panel[sym]["close"].iloc[: t_loc + 1]
            for sym in panel
        }
        weights = compute_haa_targets(
            close_panel,
            offensive=self.offensive,
            defensive=self.defensive,
            canary=self.canary,
            top_n=self.top_n,
            leverage=1.0,  # apply leverage on sizing below (matches backtest)
        )

        # Regime label for logging.
        if not weights:
            self.current_regime = "insufficient-history"
            return
        risk_off = any(d in weights for d in self.defensive) and all(
            o not in weights for o in self.offensive
        )
        self.current_regime = "RISK-OFF (defensive)" if risk_off else "RISK-ON"

        leveraged_equity = equity * self.leverage
        targets: Dict[str, float] = {}
        all_syms = set(self.portfolio.positions.keys()) | set(weights.keys())
        for sym in all_syms:
            w = weights.get(sym, 0.0)
            price = close_prices.get(sym, 0.0)
            if price <= 0:
                if self.portfolio.positions.get(sym, 0.0) > 0:
                    targets[sym] = 0.0  # liquidate untradable
                continue
            targets[sym] = (w * leveraged_equity) / price

        # Execute sells first (free cash), then buys, at bar-t close.
        sells = {s: q for s, q in targets.items() if q < self.portfolio.positions.get(s, 0.0)}
        buys = {s: q for s, q in targets.items() if s not in sells}
        for sym, target_qty in {**sells, **buys}.items():
            price = close_prices.get(sym, 0.0)
            if price <= 0:
                continue
            current_qty = self.portfolio.positions.get(sym, 0.0)
            delta = target_qty - current_qty
            if abs(delta) < 1e-9:
                continue
            if delta > 0:
                self._buy(t, sym, delta, price, target_qty, w=weights.get(sym, 0.0))
            else:
                self._sell(t, sym, -delta, price, target_qty, w=weights.get(sym, 0.0))

    # ------------------------------------------------------------------
    # Fills (virtual)
    # ------------------------------------------------------------------

    def _buy(self, t, sym, qty, price, target_qty, *, w) -> None:
        fill_price = price * (1.0 + self.slippage_bps / 10_000)
        gross = qty * fill_price
        fee = gross * (self.commission_bps / 10_000)
        # Unlevered: cap by cash (no borrowing). Levered: allow negative cash.
        if self.leverage <= 1.0 and gross + fee > self.portfolio.cash + 1e-6:
            affordable = self.portfolio.cash / (1.0 + self.commission_bps / 10_000)
            qty = affordable / fill_price
            if qty < 1e-9:
                return
            gross = qty * fill_price
            fee = gross * (self.commission_bps / 10_000)
        self.portfolio.cash -= gross + fee
        prev_qty = self.portfolio.positions.get(sym, 0.0)
        prev_avg = self.portfolio.average_cost.get(sym, 0.0)
        new_qty = prev_qty + qty
        if new_qty > 1e-12:
            self.portfolio.average_cost[sym] = (prev_avg * prev_qty + fill_price * qty) / new_qty
        self.portfolio.positions[sym] = new_qty
        self.portfolio.trade_history.append(
            Trade2(
                timestamp=pd.Timestamp(t).isoformat(), symbol=sym, side="BUY",
                quantity=float(qty), price=float(fill_price), gross_value=float(gross),
                fee=float(fee), cash_after=float(self.portfolio.cash),
                position_after=float(new_qty), realized_pnl=0.0, weight_target=float(w),
            )
        )

    def _sell(self, t, sym, qty, price, target_qty, *, w) -> None:
        current_qty = self.portfolio.positions.get(sym, 0.0)
        qty = min(qty, current_qty)
        if qty < 1e-9:
            return
        fill_price = price * (1.0 - self.slippage_bps / 10_000)
        gross = qty * fill_price
        fee = gross * (self.commission_bps / 10_000)
        avg_cost = self.portfolio.average_cost.get(sym, fill_price)
        realized = (fill_price - avg_cost) * qty - fee
        self.portfolio.cash += gross - fee
        new_qty = current_qty - qty
        self.portfolio.positions[sym] = max(new_qty, 0.0)
        if new_qty <= 1e-12:
            self.portfolio.average_cost.pop(sym, None)
            self.portfolio.positions.pop(sym, None)
        self.portfolio.trade_history.append(
            Trade2(
                timestamp=pd.Timestamp(t).isoformat(), symbol=sym, side="SELL",
                quantity=float(qty), price=float(fill_price), gross_value=float(gross),
                fee=float(fee), cash_after=float(self.portfolio.cash),
                position_after=float(max(new_qty, 0.0)), realized_pnl=float(realized),
                weight_target=float(w),
            )
        )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _close_prices(self, t: pd.Timestamp, panel: Dict[str, pd.DataFrame]) -> Dict[str, float]:
        prices: Dict[str, float] = {}
        for sym in self._all_symbols:
            if sym in panel:
                val = panel[sym].loc[t, "close"]
                if not pd.isna(val):
                    prices[sym] = float(val)
        return prices

    def _record_equity(self, t, close_prices, equity) -> None:
        symbol_data: Dict[str, Dict[str, float]] = {}
        for sym in self._all_symbols:
            qty = self.portfolio.positions.get(sym, 0.0)
            price = close_prices.get(sym, 0.0)
            mv = qty * price
            symbol_data[sym] = {
                "quantity": qty,
                "close_price": price,
                "market_value": mv,
                "weight": (mv / equity) if equity > 0 else 0.0,
            }
        self.portfolio.equity_curve.append(
            PortfolioEquityPoint(
                timestamp=pd.Timestamp(t).isoformat(),
                cash=float(self.portfolio.cash),
                equity=float(equity),
                symbol_data=symbol_data,
            )
        )

    # ------------------------------------------------------------------
    # State persistence
    # ------------------------------------------------------------------

    def to_state(self) -> Dict[str, Any]:
        return {
            "kind": "haa_live",
            "offensive": self.offensive,
            "defensive": self.defensive,
            "canary": self.canary,
            "top_n": self.top_n,
            "initial_cash": self.initial_cash,
            "commission_bps": self.commission_bps,
            "slippage_bps": self.slippage_bps,
            "leverage": self.leverage,
            "borrow_rate_annual": self.borrow_rate_annual,
            "last_rebalance_month": self.last_rebalance_month,
            "last_processed": self.last_processed,
            "current_regime": self.current_regime,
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
    def from_state(cls, state: Dict[str, Any]) -> "HAALiveTrader":
        trader = cls(
            offensive=list(state["offensive"]),
            defensive=list(state["defensive"]),
            canary=str(state["canary"]),
            top_n=int(state.get("top_n", 4)),
            initial_cash=float(state["initial_cash"]),
            commission_bps=float(state.get("commission_bps", 1.0)),
            slippage_bps=float(state.get("slippage_bps", 2.0)),
            leverage=float(state.get("leverage", 1.0)),
            borrow_rate_annual=float(state.get("borrow_rate_annual", 0.05)),
        )
        trader.last_rebalance_month = state.get("last_rebalance_month")
        trader.last_processed = state.get("last_processed")
        trader.current_regime = str(state.get("current_regime", "n/a"))
        p = state["portfolio"]
        trader.portfolio.initial_cash = float(p["initial_cash"])
        trader.portfolio.cash = float(p["cash"])
        trader.portfolio.positions = {k: float(v) for k, v in p.get("positions", {}).items()}
        trader.portfolio.average_cost = {k: float(v) for k, v in p.get("average_cost", {}).items()}
        trader.portfolio.trade_history = [Trade2(**d) for d in p.get("trade_history", [])]
        trader.portfolio.equity_curve = [PortfolioEquityPoint(**d) for d in p.get("equity_curve", [])]
        return trader


def save_state(trader: HAALiveTrader, path: Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(trader.to_state(), indent=2, ensure_ascii=False), encoding="utf-8")


def load_state(path: Path) -> HAALiveTrader:
    return HAALiveTrader.from_state(json.loads(Path(path).read_text(encoding="utf-8")))


# ---------------------------------------------------------------------------
# CLI runner
# ---------------------------------------------------------------------------


def _resolve_state_path(config: Dict[str, Any]) -> Path:
    raw = config.get("state_path", "examples/haa_papertrade_state.json")
    p = Path(raw)
    if not p.is_absolute():
        p = PROJECT_ROOT / p
    return p


def _make_trader(config: Dict[str, Any], state_path: Path) -> HAALiveTrader:
    if state_path.exists():
        print(f"Restoring state from {state_path}")
        return load_state(state_path)
    return HAALiveTrader(
        offensive=[str(s) for s in config["offensive"]],
        defensive=[str(s) for s in config["defensive"]],
        canary=str(config["canary"]),
        top_n=int(config.get("top_n", 4)),
        initial_cash=float(config.get("initial_cash", 100_000.0)),
        commission_bps=float(config.get("commission_bps", 1.0)),
        slippage_bps=float(config.get("slippage_bps", 2.0)),
        leverage=float(config.get("leverage", 1.0)),
        borrow_rate_annual=float(config.get("borrow_rate_annual", 0.05)),
    )


def _print_status(trader: HAALiveTrader) -> None:
    if not trader.portfolio.equity_curve:
        print("  (no bars processed yet)")
        return
    latest = trader.portfolio.equity_curve[-1]
    equity = latest.equity
    # Current-month return: from the first equity point in the current month.
    month_ret = float("nan")
    cur_month = pd.Timestamp(latest.timestamp).strftime("%Y-%m")
    month_start_eq = None
    for pt in trader.portfolio.equity_curve:
        if pd.Timestamp(pt.timestamp).strftime("%Y-%m") == cur_month:
            month_start_eq = pt.equity
            break
    if month_start_eq:
        month_ret = (equity / month_start_eq - 1.0) * 100.0
    print(f"  {latest.timestamp}  equity={equity:,.2f}  cash={latest.cash:,.2f}")
    print(f"  Regime: {trader.current_regime}   Month-to-date return: {month_ret:.2f}%")
    print("  Holdings:")
    held = False
    for sym, data in latest.symbol_data.items():
        qty = data.get("quantity", 0.0)
        if abs(qty) < 1e-9:
            continue
        held = True
        print(f"    {sym}: qty={qty:.4f}  mkt_val={data.get('market_value',0.0):,.2f}  weight={data.get('weight',0.0):.1%}")
    if not held:
        print("    (all cash)")


def run_haa_papertrade(config: Dict[str, Any], interval_seconds: int, once: bool = False) -> None:
    state_path = _resolve_state_path(config)
    offensive = [str(s) for s in config["offensive"]]
    defensive = [str(s) for s in config["defensive"]]
    canary = str(config["canary"])
    universe = list(dict.fromkeys(offensive + defensive + [canary]))
    interval = str(config.get("interval", "1d"))
    warmup_days = int(config.get("warmup_days", _DEFAULT_WARMUP_DAYS))
    data_source = str(config.get("data_source", "yfinance")).lower()

    if data_source != "yfinance":
        print(
            "ERROR: HAA live paper trading requires real adjusted (total-return) data. "
            f"data_source={data_source!r} is not supported. Set data_source: yfinance."
        )
        return

    trader = _make_trader(config, state_path)

    print("Simulation-only HAA paper trading started. No real orders will be sent.")
    print(f"Universe ({len(universe)}): {universe}")
    print(f"Leverage: {trader.leverage:.2f}   State file: {state_path}")

    def _do_iteration() -> None:
        try:
            end = pd.Timestamp.utcnow().date() + pd.Timedelta(days=1)
            start = end - pd.Timedelta(days=warmup_days)

            panel, common_index = build_aligned_panel(
                universe,
                str(start),
                str(end),
                interval,
                data_source="yfinance",
                fallback_to_synthetic=False,  # HAA needs real adjusted data
                auto_adjust=True,
            )

            # Exclude the most-recent (potentially unconfirmed) daily bar.
            today_naive = pd.Timestamp.utcnow().normalize().tz_localize(None)
            cutoff_index = common_index
            if len(common_index) > 0:
                last_bar = pd.Timestamp(common_index[-1])
                last_naive = last_bar.tz_localize(None) if last_bar.tzinfo is None else last_bar.tz_convert("UTC").tz_localize(None)
                if last_naive.normalize() >= today_naive:
                    cutoff_index = common_index[:-1]

            if len(cutoff_index) < len(common_index):
                trimmed = {sym: df.loc[df.index.isin(cutoff_index)] for sym, df in panel.items()}
            else:
                trimmed = panel

            last_t = trader.advance(trimmed, cutoff_index)

            if last_t is not None:
                print(f"Processed confirmed bars up to {last_t}")
            else:
                print("No new confirmed bars to process.")

            save_state(trader, state_path)
            print(f"State saved to {state_path}")
            _print_status(trader)

        except Exception as exc:  # noqa: BLE001
            print(f"Iteration error; state preserved and will retry: {exc}")
            try:
                save_state(trader, state_path)
            except Exception:  # noqa: BLE001
                pass

    try:
        if once:
            _do_iteration()
            print("--once flag set; exiting after one iteration. No real orders were sent.")
        else:
            while True:
                _do_iteration()
                time.sleep(interval_seconds)
    except KeyboardInterrupt:
        try:
            save_state(trader, state_path)
        except Exception:  # noqa: BLE001
            pass
        print("\nStopped safely by Ctrl-C. Virtual state saved; no real orders were sent.")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run simulation-only HAA paper trading.")
    parser.add_argument(
        "--config",
        type=Path,
        default=PROJECT_ROOT / "configs" / "haa_balanced_growth_lev.yaml",
    )
    parser.add_argument("--interval-seconds", type=int, default=None, help="Override polling interval seconds.")
    parser.add_argument("--once", action="store_true", help="Process one iteration only, then exit.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    config = load_yaml_config(args.config)
    interval_seconds = int(args.interval_seconds or config.get("interval_seconds", 3600))
    run_haa_papertrade(config, interval_seconds, once=args.once)


if __name__ == "__main__":
    main()
