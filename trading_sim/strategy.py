"""Strategy abstractions and sample long-only strategies.

SAFETY NOTICE: Strategies in this module only produce target-position signals
for a local simulator. They never submit real broker orders.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional, Type

import pandas as pd

logger = logging.getLogger(__name__)


class StrategyError(ValueError):
    """Raised for invalid strategy names or parameters."""


class Strategy(ABC):
    """Base class for vectorized target-position strategies.

    Implement ``generate_signals`` to return a Series aligned with OHLCV bars:
    ``1`` means target long exposure and ``0`` means no position. The engine
    handles the bias-safe execution rule: a signal known at bar *t* is executed
    at the next bar's open, never at bar *t* close.
    """

    name: str = "base"

    @abstractmethod
    def generate_signals(self, df: pd.DataFrame) -> pd.Series:
        """Return target position signals, where 1=long and 0=flat."""

    def _finalize(self, signals: pd.Series, df: pd.DataFrame) -> pd.Series:
        clean = signals.reindex(df.index).fillna(0).astype(int)
        clean = clean.clip(lower=0, upper=1)
        clean.name = "signal"
        return clean


@dataclass
class SMACrossStrategy(Strategy):
    """Long when short SMA is above long SMA; flat otherwise."""

    short_window: int = 20
    long_window: int = 50
    name: str = "sma_cross"

    def __post_init__(self) -> None:
        if self.short_window <= 0 or self.long_window <= 0:
            raise StrategyError("SMA windows must be positive")
        if self.short_window >= self.long_window:
            raise StrategyError("short_window must be smaller than long_window")

    def generate_signals(self, df: pd.DataFrame) -> pd.Series:
        short_sma = df["close"].rolling(self.short_window, min_periods=self.short_window).mean()
        long_sma = df["close"].rolling(self.long_window, min_periods=self.long_window).mean()
        raw = (short_sma > long_sma).astype(int)
        return self._finalize(raw, df)


@dataclass
class RSIThresholdStrategy(Strategy):
    """Long-only RSI strategy: enter oversold, exit overbought."""

    period: int = 14
    buy_threshold: float = 30.0
    sell_threshold: float = 70.0
    name: str = "rsi_threshold"

    def __post_init__(self) -> None:
        if self.period <= 0:
            raise StrategyError("RSI period must be positive")
        if not 0 < self.buy_threshold < self.sell_threshold < 100:
            raise StrategyError("RSI thresholds must satisfy 0 < buy < sell < 100")

    def generate_signals(self, df: pd.DataFrame) -> pd.Series:
        rsi = _rsi(df["close"], self.period)
        signals = pd.Series(0, index=df.index, dtype=int)
        in_position = False
        for timestamp, value in rsi.items():
            if pd.isna(value):
                signals.loc[timestamp] = int(in_position)
                continue
            if not in_position and value < self.buy_threshold:
                in_position = True
            elif in_position and value > self.sell_threshold:
                in_position = False
            signals.loc[timestamp] = int(in_position)
        return self._finalize(signals, df)


def _rsi(close: pd.Series, period: int) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    avg_gain = gain.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, pd.NA)
    rsi = 100 - (100 / (1 + rs))
    return rsi.fillna(50.0)


_STRATEGY_REGISTRY: Dict[str, Type[Strategy]] = {}


def register_strategy(name: str) -> Callable[[Type[Strategy]], Type[Strategy]]:
    """Register a strategy class under a config-friendly name."""

    def decorator(cls: Type[Strategy]) -> Type[Strategy]:
        _STRATEGY_REGISTRY[name] = cls
        return cls

    return decorator


@dataclass
class BuyAndHoldStrategy(Strategy):
    """Always long: returns signal=1 for every bar. Useful for static-weight portfolio allocation."""

    name: str = "buy_and_hold"

    def generate_signals(self, df: pd.DataFrame) -> pd.Series:
        raw = pd.Series(1, index=df.index, dtype=int)
        return self._finalize(raw, df)


@dataclass
class MARegimeStrategy(Strategy):
    """Long when close is above the long-term SMA; flat otherwise.

    Encodes the macro thesis: "only hold an asset when it is in an uptrend."
    A common use-case is a 200-day SMA regime filter — buy gold, SPY, or any
    single-name when it is trading above its 200-day moving average.
    """

    ma_window: int = 200
    name: str = "ma_regime"

    def __post_init__(self) -> None:
        if self.ma_window <= 0:
            raise StrategyError("ma_window must be positive")

    def generate_signals(self, df: pd.DataFrame) -> pd.Series:
        sma = df["close"].rolling(self.ma_window, min_periods=self.ma_window).mean()
        raw = (df["close"] > sma).astype(int)
        return self._finalize(raw, df)


@dataclass
class TimeSeriesMomentumStrategy(Strategy):
    """Long when the trailing N-bar return exceeds a threshold; flat otherwise.

    Implements time-series momentum ("buy what has gone up over the past N bars").
    Signal: close / close.shift(lookback) - 1 > threshold  →  1, else 0.
    """

    lookback: int = 90
    threshold: float = 0.0
    name: str = "momentum"

    def __post_init__(self) -> None:
        if self.lookback <= 0:
            raise StrategyError("lookback must be positive")

    def generate_signals(self, df: pd.DataFrame) -> pd.Series:
        trailing_return = df["close"] / df["close"].shift(self.lookback) - 1
        raw = (trailing_return > self.threshold).astype(int)
        return self._finalize(raw, df)


@dataclass
class DonchianBreakoutStrategy(Strategy):
    """Turtle/Donchian channel breakout strategy (long-only, stateful).

    Entry: close breaks above the highest high of the past entry_window bars
           (excluding the current bar — look-ahead safe via shift(1)).
    Exit:  close breaks below the lowest low of the past exit_window bars
           (excluding the current bar — look-ahead safe via shift(1)).
    Between signals the previous position is held.
    """

    entry_window: int = 20
    exit_window: int = 10
    name: str = "donchian_breakout"

    def __post_init__(self) -> None:
        if self.entry_window <= 0 or self.exit_window <= 0:
            raise StrategyError("entry_window and exit_window must be positive")

    def generate_signals(self, df: pd.DataFrame) -> pd.Series:
        high_col = df["high"] if "high" in df.columns else df["close"]
        low_col = df["low"] if "low" in df.columns else df["close"]

        # Shift(1) so the current bar is not included in the window (no look-ahead)
        upper = high_col.shift(1).rolling(self.entry_window, min_periods=self.entry_window).max()
        lower = low_col.shift(1).rolling(self.exit_window, min_periods=self.exit_window).min()

        signals = pd.Series(0, index=df.index, dtype=int)
        in_position = False
        for i, (timestamp, close) in enumerate(df["close"].items()):
            if pd.isna(close):
                signals.loc[timestamp] = int(in_position)
                continue
            u = upper.loc[timestamp]
            l = lower.loc[timestamp]
            if not in_position:
                if not pd.isna(u) and close > u:
                    in_position = True
            else:
                if not pd.isna(l) and close < l:
                    in_position = False
            signals.loc[timestamp] = int(in_position)
        return self._finalize(signals, df)


@dataclass
class MacroRegimeStrategy(Strategy):
    """Long when macro-economic conditions are risk-on; flat when risk-off.

    Uses the three-condition regime model from trading_sim.macro:
      1. Yield curve slope (T10Y2Y >= 0 or TNX-IRX proxy)
      2. VIX below its 200-day moving average
      3. SPY above its 200-day SMA (evaluated using the price series supplied
         to generate_signals, assumed to be SPY or a broad-market proxy)

    All macro series are fetched once in the constructor for the full
    start→end window and cached.  generate_signals() reindexes the cached
    regime to the bar index of the supplied DataFrame.

    Fallback behaviour
    ------------------
    If the macro data download fails (e.g. network-restricted CI, synthetic
    data environments), the strategy falls back to "always long" (regime=1
    for every bar) and logs a warning.  This ensures smoke-tests using
    synthetic OHLCV complete without network access.

    NOTE: This strategy does NOT submit real orders.  It generates 1/0
    signals for the local simulation engine only.

    Args:
        start: ISO date string for the start of the macro data window.
               Should match or precede the backtest start date.
        end:   ISO date string for the end of the macro data window.
               None = fetch latest available.
        use_fred: Whether to include FRED series (T10Y2Y etc.). Default True.
    """

    start: str = "2010-01-01"
    end: Optional[str] = None
    use_fred: bool = True
    name: str = "macro_regime"

    # Internal: cached regime DataFrame, populated on first generate_signals call
    _regime_cache: Optional[pd.DataFrame] = field(default=None, init=False, repr=False, compare=False)
    _fallback: bool = field(default=False, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        # Pre-fetch macro data eagerly so any network issues are surfaced early.
        self._load_macro()

    def _load_macro(self) -> None:
        """Fetch and cache the macro regime DataFrame."""
        try:
            from trading_sim.macro import fetch_macro_series, compute_regime  # noqa: PLC0415
        except ImportError as exc:
            logger.warning("macro module unavailable (%s); MacroRegimeStrategy will use fallback (all long)", exc)
            self._fallback = True
            return

        try:
            macro = fetch_macro_series(self.start, self.end, "1d", use_fred=self.use_fred)
            if not macro:
                logger.warning("fetch_macro_series returned no series; MacroRegimeStrategy will use fallback (all long)")
                self._fallback = True
                return
            # We pass spy_close=None here; trend condition is added in generate_signals
            # using the actual price series supplied at backtest time.
            self._regime_cache = macro  # store raw macro; compute in generate_signals
        except Exception as exc:  # noqa: BLE001
            logger.warning("Macro data fetch failed (%s); MacroRegimeStrategy will use fallback (all long)", exc)
            self._fallback = True

    def generate_signals(self, df: pd.DataFrame) -> pd.Series:
        """Return regime-based signals (1=risk-on, 0=risk-off) aligned to df.index."""
        if self._fallback or self._regime_cache is None:
            logger.warning("MacroRegimeStrategy: using fallback (all long) — no macro data")
            raw = pd.Series(1, index=df.index, dtype=int)
            return self._finalize(raw, df)

        try:
            from trading_sim.macro import compute_regime  # noqa: PLC0415
        except ImportError:
            raw = pd.Series(1, index=df.index, dtype=int)
            return self._finalize(raw, df)

        try:
            # Use df["close"] as the SPY/trend proxy (the asset being backtested)
            spy_close = df["close"] if "close" in df.columns else None
            regime_df = compute_regime(self._regime_cache, spy_close=spy_close)

            # Reindex to bar dates; forward-fill (regime changes at market close,
            # affects the next trading day's open — no look-ahead because
            # compute_regime uses rolling means up to and including each date).
            regime_series = regime_df["regime"].reindex(df.index, method="ffill")
            regime_series = regime_series.fillna(1).astype(int)  # default to risk-on on missing
        except Exception as exc:  # noqa: BLE001
            logger.warning("compute_regime failed (%s); using fallback (all long)", exc)
            regime_series = pd.Series(1, index=df.index, dtype=int)

        return self._finalize(regime_series, df)


# Register built-ins after class definition to keep extension mechanism obvious.
register_strategy("sma_cross")(SMACrossStrategy)
register_strategy("rsi_threshold")(RSIThresholdStrategy)
register_strategy("buy_and_hold")(BuyAndHoldStrategy)
register_strategy("ma_regime")(MARegimeStrategy)
register_strategy("momentum")(TimeSeriesMomentumStrategy)
register_strategy("donchian_breakout")(DonchianBreakoutStrategy)
register_strategy("macro_regime")(MacroRegimeStrategy)


def available_strategies() -> list[str]:
    """Return registered strategy names."""

    return sorted(_STRATEGY_REGISTRY)


def create_strategy(name: str, params: Dict[str, Any] | None = None) -> Strategy:
    """Instantiate a registered strategy by name."""

    try:
        cls = _STRATEGY_REGISTRY[name]
    except KeyError as exc:
        raise StrategyError(f"Unknown strategy '{name}'. Available: {available_strategies()}") from exc
    return cls(**(params or {}))
