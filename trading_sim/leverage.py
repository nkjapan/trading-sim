"""Leverage-aware backtest engine for simulation-only risk analysis.

SAFETY NOTICE: This module is simulation-only. It never imports or calls any
broker/exchange order API. All positions, fills, and account state are local
virtual data only.

Bias-safe rule (same as SimulationEngine):
  Signal observed at bar-t close → executed at bar-(t+1) open.
"""

from __future__ import annotations

from typing import Any, Dict, Tuple

import pandas as pd

from trading_sim.metrics import calculate_metrics


def run_leveraged_backtest(
    bars: pd.DataFrame,
    signals: pd.Series,
    *,
    leverage: float,
    borrow_rate_annual: float = 0.05,
    commission_bps: float = 1.0,
    slippage_bps: float = 2.0,
    initial_cash: float = 100_000.0,
    periods_per_year: int = 252,
) -> Tuple[pd.DataFrame, pd.DataFrame, Dict[str, Any]]:
    """Run a leveraged backtest.

    Args:
        bars: OHLCV DataFrame (datetime index, columns: open/high/low/close/volume).
        signals: Series aligned to bars.index — values are 1 (long) or 0 (flat).
        leverage: Exposure multiplier (1.0 = unlevered, 2.0 = 2x long, etc.).
        borrow_rate_annual: Annual interest rate for borrowed cash (short the risk-free).
        commission_bps: One-way commission in basis points applied at fill.
        slippage_bps: One-way slippage in basis points applied at fill.
        initial_cash: Starting capital in USD.
        periods_per_year: Trading periods per year for metrics (252 for daily).

    Returns:
        (equity_df, trades_df, metrics)
        equity_df: DataFrame with columns [timestamp, equity, cash, position, close_price].
        trades_df: DataFrame with columns compatible with calculate_metrics
                   (side="BUY"/"SELL", realized_pnl, and others).
        metrics: Dict from calculate_metrics, plus "wiped_out" bool key.

    Bias safety:
        signal[t] is observed after bar-t close; it is executed at bar-(t+1) open.
        This is implemented via a pending_signal variable that is shifted by one bar.
    """
    if initial_cash <= 0:
        raise ValueError("initial_cash must be positive")
    if leverage < 0:
        raise ValueError("leverage must be non-negative")

    # Align signals to bar index; missing → 0
    aligned_signals = signals.reindex(bars.index).fillna(0).clip(lower=0, upper=1)

    cash = initial_cash
    position = 0.0        # float shares (fractional allowed)
    avg_cost = 0.0        # average fill price of open position

    equity_rows = []
    trade_rows = []

    wiped_out = False
    pending_signal = None   # signal seen at bar-t, executed at bar-(t+1)
    pending_target_exposure = None

    borrow_rate_daily = borrow_rate_annual / periods_per_year
    fee_rate = commission_bps / 10_000
    slip_buy = 1.0 + slippage_bps / 10_000
    slip_sell = 1.0 - slippage_bps / 10_000

    for i, (ts, bar) in enumerate(bars.iterrows()):
        open_price = float(bar["open"])
        close_price = float(bar["close"])
        ts_str = pd.Timestamp(ts).isoformat()

        # --- Step 1: Execute pending order from previous bar's signal ---
        if not wiped_out and pending_target_exposure is not None:
            target_exposure = pending_target_exposure  # e.g. 2.0 × signal

            # Current equity (mark-to-market using previous-bar close was recorded;
            # at this open we use current mark as the base)
            current_equity = cash + position * open_price

            if current_equity <= 0:
                wiped_out = True
                position = 0.0
                cash = 0.0
            else:
                target_position_value = target_exposure * current_equity
                target_shares = target_position_value / open_price
                delta_shares = target_shares - position

                if abs(delta_shares) > 1e-9:  # meaningful trade
                    if delta_shares > 0:
                        # Buy more shares (may borrow cash)
                        fill_price = open_price * slip_buy
                        gross = delta_shares * fill_price
                        fee = gross * fee_rate
                        old_position_value = position * avg_cost if position > 0 else 0.0
                        cash -= gross + fee
                        if position + delta_shares > 0:
                            avg_cost = (old_position_value + gross) / (position + delta_shares)
                        position += delta_shares
                        trade_rows.append({
                            "timestamp": ts_str,
                            "side": "BUY",
                            "quantity": delta_shares,
                            "price": fill_price,
                            "gross_value": gross,
                            "fee": fee,
                            "cash_after": cash,
                            "position_after": position,
                            "realized_pnl": 0.0,
                            "exit_reason": "signal",
                        })
                    else:
                        # Sell shares (reduce position)
                        sell_shares = -delta_shares
                        fill_price = open_price * slip_sell
                        gross = sell_shares * fill_price
                        fee = gross * fee_rate
                        realized_pnl = (fill_price - avg_cost) * sell_shares - fee
                        cash += gross - fee
                        position -= sell_shares
                        if position < 1e-9:
                            position = 0.0
                            avg_cost = 0.0
                        trade_rows.append({
                            "timestamp": ts_str,
                            "side": "SELL",
                            "quantity": sell_shares,
                            "price": fill_price,
                            "gross_value": gross,
                            "fee": fee,
                            "cash_after": cash,
                            "position_after": position,
                            "realized_pnl": realized_pnl,
                            "exit_reason": "signal",
                        })

        # --- Step 2: Apply borrow cost (charged on negative cash balance) ---
        if not wiped_out and cash < 0:
            cash -= abs(cash) * borrow_rate_daily

        # --- Step 3: Mark-to-market at bar close ---
        equity = cash + position * close_price

        # --- Step 4: Margin call / wipeout check ---
        if not wiped_out and equity <= 0:
            wiped_out = True
            # Force close all positions (margin call)
            if position > 0:
                fill_price = close_price * slip_sell
                gross = position * fill_price
                fee = gross * fee_rate
                realized_pnl = (fill_price - avg_cost) * position - fee
                cash += gross - fee
                trade_rows.append({
                    "timestamp": ts_str,
                    "side": "SELL",
                    "quantity": position,
                    "price": fill_price,
                    "gross_value": gross,
                    "fee": fee,
                    "cash_after": cash,
                    "position_after": 0.0,
                    "realized_pnl": realized_pnl,
                    "exit_reason": "margin_call",
                })
                position = 0.0
                avg_cost = 0.0
            equity = max(cash, 0.0)

        equity_rows.append({
            "timestamp": ts_str,
            "equity": equity,
            "cash": cash,
            "position": position,
            "close_price": close_price,
        })

        # --- Step 5: Record signal for next bar (bias-safe: t+1 open) ---
        if not wiped_out:
            sig = float(aligned_signals.loc[ts])
            pending_target_exposure = leverage * sig
        else:
            pending_target_exposure = 0.0

    equity_df = pd.DataFrame(equity_rows)
    if not equity_df.empty:
        equity_df["timestamp"] = pd.to_datetime(equity_df["timestamp"])

    trades_df = pd.DataFrame(trade_rows) if trade_rows else pd.DataFrame(
        columns=["timestamp", "side", "quantity", "price", "gross_value",
                 "fee", "cash_after", "position_after", "realized_pnl", "exit_reason"]
    )

    metrics = calculate_metrics(equity_df, trades_df, periods_per_year=periods_per_year)
    metrics["wiped_out"] = wiped_out

    return equity_df, trades_df, metrics


def run_leveraged_from_config(config: Dict[str, Any]) -> Tuple[pd.DataFrame, pd.DataFrame, Dict[str, Any]]:
    """Build bars + signals from config dict and call run_leveraged_backtest.

    Config keys:
        ticker, start, end, interval, data_source, fallback_to_synthetic,
        strategy, strategy_params, leverage, borrow_rate_annual,
        commission_bps, slippage_bps, initial_cash.
    """
    from trading_sim.data import DataDownloadError, generate_synthetic_ohlcv, get_ohlcv
    from trading_sim.strategy import create_strategy
    from trading_sim.backtest import _periods_per_year

    ticker = str(config["ticker"])
    start = str(config["start"])
    end = config.get("end")
    interval = str(config.get("interval", "1d"))
    data_source = str(config.get("data_source", "yfinance")).lower()
    fallback = bool(config.get("fallback_to_synthetic", False))

    if data_source == "synthetic":
        bars = generate_synthetic_ohlcv(ticker, start, end, interval)
    else:
        try:
            bars = get_ohlcv(ticker, start, end, interval)
        except DataDownloadError:
            if not fallback:
                raise
            bars = generate_synthetic_ohlcv(ticker, start, end, interval)

    strategy = create_strategy(str(config.get("strategy", "ma_regime")), config.get("strategy_params") or {})
    signals = strategy.generate_signals(bars)

    return run_leveraged_backtest(
        bars,
        signals,
        leverage=float(config.get("leverage", 1.0)),
        borrow_rate_annual=float(config.get("borrow_rate_annual", 0.05)),
        commission_bps=float(config.get("commission_bps", 1.0)),
        slippage_bps=float(config.get("slippage_bps", 2.0)),
        initial_cash=float(config.get("initial_cash", 100_000.0)),
        periods_per_year=_periods_per_year(interval),
    )
