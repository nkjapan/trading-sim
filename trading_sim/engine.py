"""Shared event-driven simulation engine for backtests and paper trading.

SAFETY NOTICE: This engine is simulation-only. It does not import, connect to,
or call any broker/exchange order API. Orders are local virtual intents, fills
are synthetic next-bar-open fills, and account state is local data only.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, Optional
import json

import pandas as pd


@dataclass
class Trade:
    """A completed or opening-side trade event in the simulator."""

    timestamp: str
    side: str
    quantity: int
    price: float
    gross_value: float
    fee: float
    cash_after: float
    position_after: int
    realized_pnl: float = 0.0
    exit_reason: str = "signal"


@dataclass
class EquityPoint:
    """Equity snapshot recorded after every processed bar."""

    timestamp: str
    cash: float
    position: int
    close_price: float
    equity: float
    signal: int


@dataclass
class Portfolio:
    """Single-symbol, cash + long-only share portfolio."""

    initial_cash: float
    cash: float
    position: int = 0
    average_cost: float = 0.0
    trade_history: list[Trade] = field(default_factory=list)
    equity_curve: list[EquityPoint] = field(default_factory=list)

    @classmethod
    def with_initial_cash(cls, initial_cash: float) -> "Portfolio":
        return cls(initial_cash=initial_cash, cash=initial_cash)

    def mark_to_market(self, close_price: float) -> float:
        return float(self.cash + self.position * close_price)


class SimulationEngine:
    """Bias-safe shared execution engine.

    The engine consumes bars one by one and target signals generated from each
    bar. A signal change observed on bar *t* is stored as a pending target and
    executed on the open of bar *t+1*. This keeps backtest and papertrade logic
    identical and avoids look-ahead bias.
    """

    def __init__(
        self,
        *,
        initial_cash: float,
        allocation_pct: float = 1.0,
        commission_bps: float = 0.0,
        slippage_bps: float = 0.0,
        portfolio: Optional[Portfolio] = None,
        pending_target: Optional[int] = None,
        last_signal: int = 0,
    ) -> None:
        if initial_cash <= 0:
            raise ValueError("initial_cash must be positive")
        if not 0 < allocation_pct <= 1:
            raise ValueError("allocation_pct must satisfy 0 < allocation_pct <= 1")
        if commission_bps < 0 or slippage_bps < 0:
            raise ValueError("commission_bps and slippage_bps must be non-negative")
        self.allocation_pct = allocation_pct
        self.commission_bps = commission_bps
        self.slippage_bps = slippage_bps
        self.portfolio = portfolio or Portfolio.with_initial_cash(initial_cash)
        self.pending_target = pending_target
        self.last_signal = int(last_signal)

    def run(self, bars: pd.DataFrame, signals: pd.Series) -> Portfolio:
        """Run a full historical simulation over OHLCV bars and signals."""

        aligned = signals.reindex(bars.index).fillna(0).astype(int)
        for timestamp, bar in bars.iterrows():
            self.step(timestamp, bar, int(aligned.loc[timestamp]))
        return self.portfolio

    def step(self, timestamp: pd.Timestamp, bar: pd.Series, signal: int) -> EquityPoint:
        """Advance the simulation by one bar using a target signal.

        Execution ordering:
        1. Fill any pending target from the previous bar at this bar's open.
        2. Record end-of-step equity using this bar's close.
        3. Store the current bar's signal for execution on the next bar.
        """

        timestamp_str = pd.Timestamp(timestamp).isoformat()
        open_price = float(bar["open"])
        close_price = float(bar["close"])

        if self.pending_target is not None:
            self._rebalance_to_target(timestamp_str, open_price, int(self.pending_target))
            self.pending_target = None

        equity = self.portfolio.mark_to_market(close_price)
        point = EquityPoint(
            timestamp=timestamp_str,
            cash=float(self.portfolio.cash),
            position=int(self.portfolio.position),
            close_price=close_price,
            equity=float(equity),
            signal=int(signal),
        )
        self.portfolio.equity_curve.append(point)

        signal = int(max(0, min(1, signal)))
        if signal != self.last_signal:
            self.pending_target = signal
            self.last_signal = signal
        return point

    def _rebalance_to_target(self, timestamp: str, open_price: float, target_signal: int) -> None:
        if target_signal == 1 and self.portfolio.position == 0:
            self._buy(timestamp, open_price)
        elif target_signal == 0 and self.portfolio.position > 0:
            self._sell_all(timestamp, open_price)

    def _buy(self, timestamp: str, open_price: float) -> None:
        fill_price = open_price * (1 + self.slippage_bps / 10_000)
        fee_rate = self.commission_bps / 10_000
        spendable_cash = self.portfolio.cash * self.allocation_pct
        quantity = int(spendable_cash // (fill_price * (1 + fee_rate)))
        if quantity <= 0:
            return
        gross_value = quantity * fill_price
        fee = gross_value * fee_rate
        self.portfolio.cash -= gross_value + fee
        self.portfolio.position += quantity
        self.portfolio.average_cost = fill_price
        self.portfolio.trade_history.append(
            Trade(
                timestamp=timestamp,
                side="BUY",
                quantity=quantity,
                price=float(fill_price),
                gross_value=float(gross_value),
                fee=float(fee),
                cash_after=float(self.portfolio.cash),
                position_after=int(self.portfolio.position),
            )
        )

    def _sell_all(self, timestamp: str, open_price: float) -> None:
        quantity = int(self.portfolio.position)
        if quantity <= 0:
            return
        fill_price = open_price * (1 - self.slippage_bps / 10_000)
        gross_value = quantity * fill_price
        fee = gross_value * (self.commission_bps / 10_000)
        realized_pnl = (fill_price - self.portfolio.average_cost) * quantity - fee
        self.portfolio.cash += gross_value - fee
        self.portfolio.position = 0
        self.portfolio.average_cost = 0.0
        self.portfolio.trade_history.append(
            Trade(
                timestamp=timestamp,
                side="SELL",
                quantity=quantity,
                price=float(fill_price),
                gross_value=float(gross_value),
                fee=float(fee),
                cash_after=float(self.portfolio.cash),
                position_after=0,
                realized_pnl=float(realized_pnl),
            )
        )

    def to_state(self) -> Dict[str, Any]:
        """Serialize engine state for local paper-trading persistence."""

        return {
            "allocation_pct": self.allocation_pct,
            "commission_bps": self.commission_bps,
            "slippage_bps": self.slippage_bps,
            "pending_target": self.pending_target,
            "last_signal": self.last_signal,
            "portfolio": {
                "initial_cash": self.portfolio.initial_cash,
                "cash": self.portfolio.cash,
                "position": self.portfolio.position,
                "average_cost": self.portfolio.average_cost,
                "trade_history": [asdict(trade) for trade in self.portfolio.trade_history],
                "equity_curve": [asdict(point) for point in self.portfolio.equity_curve],
            },
        }

    @classmethod
    def from_state(cls, state: Dict[str, Any]) -> "SimulationEngine":
        """Restore engine state written by ``to_state``."""

        p_state = state["portfolio"]
        portfolio = Portfolio(
            initial_cash=float(p_state["initial_cash"]),
            cash=float(p_state["cash"]),
            position=int(p_state.get("position", 0)),
            average_cost=float(p_state.get("average_cost", 0.0)),
            trade_history=[Trade(**item) for item in p_state.get("trade_history", [])],
            equity_curve=[EquityPoint(**item) for item in p_state.get("equity_curve", [])],
        )
        return cls(
            initial_cash=portfolio.initial_cash,
            allocation_pct=float(state.get("allocation_pct", 1.0)),
            commission_bps=float(state.get("commission_bps", 0.0)),
            slippage_bps=float(state.get("slippage_bps", 0.0)),
            portfolio=portfolio,
            pending_target=state.get("pending_target"),
            last_signal=int(state.get("last_signal", 0)),
        )


def save_state(engine: SimulationEngine, path: Path) -> None:
    """Persist paper-trading state as local JSON."""

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(engine.to_state(), indent=2, ensure_ascii=False), encoding="utf-8")


def load_state(path: Path) -> SimulationEngine:
    """Load paper-trading state from local JSON."""

    return SimulationEngine.from_state(json.loads(path.read_text(encoding="utf-8")))


def trades_to_frame(trades: Iterable[Trade]) -> pd.DataFrame:
    """Convert trade history to a DataFrame suitable for CSV export."""

    rows = [asdict(trade) for trade in trades]
    return pd.DataFrame(rows)


def equity_to_frame(points: Iterable[EquityPoint]) -> pd.DataFrame:
    """Convert equity curve snapshots to a DataFrame suitable for CSV export."""

    rows = [asdict(point) for point in points]
    if not rows:
        return pd.DataFrame(columns=["timestamp", "cash", "position", "close_price", "equity", "signal"])
    df = pd.DataFrame(rows)
    df["timestamp"] = pd.to_datetime(df["timestamp"])
    return df
